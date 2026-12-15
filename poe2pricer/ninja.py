"""Currency and bulk-item prices from poe.ninja.

poe.ninja builds these from GGG's Currency Exchange data (what people actually
traded in game, updated about hourly), which is a better reference for
currency than the asking prices of trade-site bulk offers. One request per
category per hour, no trade-search budget used.

Values are converted to exalted orbs. If poe.ninja is unreachable or doesn't
cover the league, callers fall back to trade-site bulk offers.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import quote

import requests

from . import __version__

log = logging.getLogger(__name__)

BASE = "https://poe.ninja/poe2/api/economy/exchange/current/overview"
CATEGORIES = ("Currency", "Fragments", "Runes", "Essences", "Ritual", "Expedition", "Delirium",
              "Breach", "Abyss", "UncutGems", "LineageSupportGems", "SoulCores", "Idols")
TTL = 60 * 60
FAIL_TTL = 5 * 60
# Generic on purpose: nothing about the user goes to third-party sites.
USER_AGENT = f"poe2pricer/{__version__} (private price-check tool)"


def _norm(name: str) -> str:
    return " ".join((name or "").lower().split())


@dataclass
class NinjaPrice:
    id: str              # poe.ninja id, often the same as the trade site's
    name: str
    category: str
    ex: float            # value of one unit in exalted orbs
    volume_div: float    # poe.ninja "volumePrimaryValue": traded volume (unit undocumented; used only as low/high)
    change_7d: float | None
    image: str

    @property
    def confidence(self) -> str:
        return "high" if self.volume_div >= 10 else "medium" if self.volume_div >= 1 else "low"

    def to_dict(self) -> dict:
        return asdict(self)


def parse_overview(data: dict, category: str) -> list[NinjaPrice]:
    core = data.get("core") or {}
    primary = core.get("primary") or "divine"
    if primary == "exalted":
        ex_per_primary = 1.0
    else:
        ex_per_primary = (core.get("rates") or {}).get("exalted")
    if not ex_per_primary:
        return []
    items = {i.get("id"): i for i in data.get("items") or []}
    out = []
    for line in data.get("lines") or []:
        meta = items.get(line.get("id")) or {}
        pv = line.get("primaryValue")
        if not pv or not meta.get("name"):
            continue
        spark = line.get("sparkline") or {}
        out.append(NinjaPrice(id=line["id"], name=meta["name"], category=category,
                              ex=pv * ex_per_primary,
                              volume_div=float(line.get("volumePrimaryValue") or 0),
                              change_7d=spark.get("totalChange"), image=meta.get("image") or ""))
    return out


class Ninja:
    def __init__(self, league_getter, cache_dir: str | Path, session: requests.Session | None = None):
        self._league = league_getter           # callable, so a league switch takes effect at once
        self.cache_dir = Path(cache_dir)
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self._lock = threading.Lock()
        self._data: dict[tuple[str, str], tuple[float, list[NinjaPrice] | None]] = {}

    # ---------------------------------------------------------------- fetch
    def category(self, category: str) -> list[NinjaPrice] | None:
        """Prices of one category; None if poe.ninja could not be reached."""
        league = self._league()
        key = (league, category)
        with self._lock:
            hit = self._data.get(key)
            if hit and time.time() - hit[0] < (TTL if hit[1] is not None else FAIL_TTL):
                return hit[1]
            prices = self._load_disk(league, category)
            if prices is None:
                prices = self._download(league, category)
            self._data[key] = (time.time(), prices)
            return prices

    def _disk_path(self, league: str, category: str) -> Path:
        safe = "".join(c if c.isalnum() else "_" for c in league)
        return self.cache_dir / f"ninja-{safe}-{category}.json"

    def _load_disk(self, league: str, category: str) -> list[NinjaPrice] | None:
        path = self._disk_path(league, category)
        try:
            if time.time() - path.stat().st_mtime < TTL:
                return parse_overview(json.loads(path.read_text(encoding="utf-8")), category)
        except (OSError, ValueError):
            pass
        return None

    def _download(self, league: str, category: str) -> list[NinjaPrice] | None:
        url = f"{BASE}?league={quote(league)}&type={category}"
        try:
            resp = self.session.get(url, timeout=20)
            resp.raise_for_status()
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            log.warning("poe.ninja %s unavailable: %s", category, exc)
            return None
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self._disk_path(league, category).write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass
        return parse_overview(data, category)

    def all(self) -> list[NinjaPrice]:
        out: list[NinjaPrice] = []
        for cat in CATEGORIES:
            out.extend(self.category(cat) or [])
        return out

    # --------------------------------------------------------------- lookup
    def currency(self, trade_id: str, name: str | None = None) -> NinjaPrice | None:
        """A currency by trade-site id (e.g. "chaos") or display name, Currency category only."""
        prices = self.category("Currency") or []
        for p in prices:
            if p.id == trade_id:
                return p
        return self._by_name(prices, name) if name else None

    def find(self, name: str) -> NinjaPrice | None:
        """Any bulk item by display name, searching every category."""
        for cat in CATEGORIES:
            hit = self._by_name(self.category(cat) or [], name)
            if hit:
                return hit
        return None

    @staticmethod
    def _by_name(prices: list[NinjaPrice], name: str) -> NinjaPrice | None:
        want = _norm(name)
        return next((p for p in prices if _norm(p.name) == want), None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
