"""Thin client for the pathofexile.com trade2 endpoints (the ones the trade website uses).

These endpoints are not part of GGG's documented OAuth API. Every price-check
tool (Exiled Exchange 2, Sidekick, ...) uses them; the expectations are an
identifiable User-Agent and strict respect of the rate-limit headers.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

from . import __version__
from .config import Config
from .ratelimit import RateLimiter

log = logging.getLogger(__name__)

BASE_URL = "https://www.pathofexile.com"
DATA_CACHE_SECONDS = 24 * 3600


class TradeAPIError(Exception):
    def __init__(self, message: str, status: int | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


def user_agent(cfg: Config) -> str:
    contact = cfg.contact.strip() or "not set"
    return f"poe2pricer/{__version__} (private price-check tool; contact: {contact})"


class TradeAPI:
    def __init__(self, cfg: Config, session: requests.Session | None = None, limiter: RateLimiter | None = None):
        self.cfg = cfg
        self.limiter = limiter or RateLimiter()
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = user_agent(cfg)
        self.session.headers["Accept"] = "application/json"
        if cfg.poesessid:
            self.session.cookies.set("POESESSID", cfg.poesessid, domain=".pathofexile.com")
        self.cache_dir = Path(cfg.cache_dir)
        # Last response headers per kind, for `diagnose`.
        self.last_headers: dict[str, dict[str, str]] = {}

    # ------------------------------------------------------------------ core
    def _request(self, kind: str, method: str, path: str, *, params=None, body=None) -> Any:
        url = BASE_URL + path
        for attempt in range(3):
            self.limiter.acquire(kind)
            try:
                resp = self.session.request(method, url, params=params, json=body, timeout=30)
            except requests.RequestException as exc:
                raise TradeAPIError(f"network error talking to the trade site: {exc}") from exc
            self.last_headers[kind] = dict(resp.headers)
            self.limiter.update(kind, resp.headers, resp.status_code)
            if resp.status_code == 429:
                log.warning("rate limited on %s (attempt %d), backing off", kind, attempt + 1)
                continue
            if resp.status_code >= 400:
                raise TradeAPIError(_error_message(resp), status=resp.status_code, body=resp.text[:2000])
            try:
                return resp.json()
            except ValueError as exc:
                raise TradeAPIError("trade site returned non-JSON (Cloudflare challenge?)",
                                    status=resp.status_code, body=resp.text[:500]) from exc
        raise TradeAPIError("still rate limited after 3 attempts", status=429)

    # ------------------------------------------------------------ data files
    def _cached_data(self, name: str) -> Any:
        """GET /api/trade2/data/<name>, cached on disk for a day (these are large and static)."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self.cache_dir / f"trade2-data-{name}.json"
        if path.exists() and time.time() - path.stat().st_mtime < DATA_CACHE_SECONDS:
            with path.open(encoding="utf-8") as fh:
                return json.load(fh)
        data = self._request("data", "GET", f"/api/trade2/data/{name}")
        with path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return data

    def leagues(self) -> Any:
        return self._cached_data("leagues")

    def stats(self) -> Any:
        return self._cached_data("stats")

    def static(self) -> Any:
        return self._cached_data("static")

    def items(self) -> Any:
        return self._cached_data("items")

    # --------------------------------------------------------------- trading
    def search(self, query: dict) -> dict:
        league = quote(self.cfg.league, safe="")
        return self._request("search", "POST", f"/api/trade2/search/poe2/{league}", body=query)

    def fetch(self, ids: list[str], search_id: str) -> list[dict]:
        out: list[dict] = []
        for i in range(0, len(ids), 10):
            chunk = ",".join(ids[i:i + 10])
            data = self._request("fetch", "GET", f"/api/trade2/fetch/{chunk}",
                                 params={"query": search_id, "realm": "poe2"})
            out.extend(r for r in data.get("result", []) if r)
        return out

    def exchange(self, have: list[str], want: list[str]) -> dict:
        league = quote(self.cfg.league, safe="")
        body = {
            "query": {"status": {"option": "online"}, "have": have, "want": want},
            "sort": {"have": "asc"},
            "engine": "new",
        }
        return self._request("exchange", "POST", f"/api/trade2/exchange/poe2/{league}", body=body)

    def search_url(self, search_id: str) -> str:
        return f"{BASE_URL}/trade2/search/poe2/{quote(self.cfg.league, safe='')}/{search_id}"

    def exchange_url(self, search_id: str) -> str:
        return f"{BASE_URL}/trade2/exchange/poe2/{quote(self.cfg.league, safe='')}/{search_id}"


def _error_message(resp: requests.Response) -> str:
    try:
        err = resp.json().get("error", {})
        msg = err.get("message") or str(err)
    except ValueError:
        msg = resp.text[:200]
    hint = ""
    if resp.status_code == 403:
        hint = (" (403: the trade site refused the request. If this persists, set poesessid in "
                "config.toml, or the site may be blocking non-browser clients)")
    elif resp.status_code == 400:
        hint = " (400: the query was rejected - see the log for the query body)"
    return f"trade site error {resp.status_code}: {msg}{hint}"
