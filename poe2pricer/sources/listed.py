"""Dump-tab monitoring through your own trade listings.

PoE2 has no API for private stash tabs. Items in a stash tab that is listed on
the trade site (a public premium tab with a price note, or a Merchant tab) are,
however, searchable by account name with full item data: icon, size, position
in the tab and the tab's name. So a listed "dump" tab can be watched:

* every `listed_poll_minutes`, one search fetches the ids of all your listings;
* ids not seen before are fetched (10 per request) and priced;
* ids that disappeared (sold, moved, vendored) are dropped;
* prices older than `reprice_after_hours` are refreshed.

Note: the trade site indexes changes with a delay of a few minutes, and a
search returns at most 100 ids.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..config import Config
from ..item import Item, from_trade_json
from ..tradeapi import TradeAPI, TradeAPIError

if TYPE_CHECKING:
    from ..__main__ import Worker
    from ..store import Store

log = logging.getLogger(__name__)
MAX_IDS = 100


def account_query(account: str, sale_type: str | None = None) -> dict:
    filters: dict = {"account": {"input": account}}
    if sale_type:
        # The trade site's default may leave out items without a price; "any" includes them.
        filters["sale_type"] = {"option": sale_type}
    return {
        "query": {
            "status": {"option": "any"},
            "stats": [{"type": "and", "filters": []}],
            "filters": {"trade_filters": {"filters": filters}},
        },
        "sort": {"price": "asc"},
    }


def fetch_listed_items(api: TradeAPI, cfg: Config) -> list[Item]:
    """One-shot: every listed item of the account (in the configured tabs)."""
    if not cfg.account_name:
        raise ValueError("set account_name in config.toml (e.g. \"Exile#1234\") to read your listings")
    data = api.search(account_query(cfg.account_name))
    items = [from_trade_json(r.get("item") or {}, r.get("listing") or {})
             for r in api.fetch(data.get("result") or [], data.get("id", ""))]
    return [i for i in items if wanted_tab(cfg, i.stash_name)]


def _norm_tab(name: str) -> str:
    return " ".join((name or "").split()).casefold()


def wanted_tab(cfg: Config, tab: str) -> bool:
    """Tab names match case-insensitively, ignoring extra spaces ("dump " == "Dump")."""
    if not cfg.listed_stash_names:
        return True
    return _norm_tab(tab) in {_norm_tab(t) for t in cfg.listed_stash_names}


MANUAL_COOLDOWN_S = 60  # "Check dump tab now" costs a search; don't let mashing it burn the budget


class ListedPoller:
    def __init__(self, api: TradeAPI, cfg: Config, store: "Store", worker: "Worker"):
        self.api, self.cfg, self.store, self.worker = api, cfg, store, worker
        self.trigger = threading.Event()
        self.status = "dump tab: not checked yet"
        self.last_poll: float | None = None
        # Listed items in tabs we don't watch: item id -> tab name. Remembered across
        # restarts so they're never fetched twice, and so we can say which tabs exist.
        self._state_path = Path(cfg.cache_dir) / "listed-state.json"
        self._other: dict[str, str] = self._load_state()
        self._sale_type_any: bool | None = None  # unknown until the first search
        self.thread = threading.Thread(target=self._run, daemon=True, name="listed-poller")

    # ------------------------------------------------------------ state file
    def _load_state(self) -> dict[str, str]:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in (data.get("other_tabs") or {}).items()}
        except (OSError, ValueError, AttributeError):
            return {}

    def _save_state(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(json.dumps({"other_tabs": self._other}), encoding="utf-8")
        except OSError:
            log.warning("could not save %s", self._state_path)

    # --------------------------------------------------------------- control
    def start(self) -> None:
        self.thread.start()

    def poll_now(self) -> str:
        """Request an immediate check, unless one ran less than a minute ago."""
        if self.last_poll is not None:
            wait = MANUAL_COOLDOWN_S - (time.time() - self.last_poll)
            if wait > 0:
                return f"checked {MANUAL_COOLDOWN_S - wait:.0f}s ago - next manual check possible in {wait:.0f}s"
        self.trigger.set()
        return "checking…"

    def _run(self) -> None:
        interval = max(1, self.cfg.listed_poll_minutes) * 60
        while True:
            try:
                self.poll_once()
            except TradeAPIError as exc:
                self.status = f"dump tab check failed: {exc}"
                log.warning(self.status)
            except Exception as exc:
                self.status = f"dump tab check crashed: {exc}"
                log.exception("listed poll failed")
            self.trigger.wait(interval)
            self.trigger.clear()

    # ------------------------------------------------------------------ poll
    def poll_once(self) -> None:
        self.status = "checking your listings…"
        data = self._search_listings()
        ids: list[str] = data.get("result") or []
        total = data.get("total", len(ids))
        complete = total <= len(ids)
        current = set(ids)

        # Items from tabs that are no longer watched (config changed) leave the list.
        unwatched = {e["key"] for e in self.store.snapshot()
                     if e["source"] == "listed" and not wanted_tab(self.cfg, e["stash"])}
        removed = self.store.remove_keys(unwatched)

        known = self.store.keys("listed")
        # Previously skipped items whose tab is now watched get fetched again.
        self._other = {k: v for k, v in self._other.items() if not wanted_tab(self.cfg, v)}
        new_ids = [i for i in ids if i not in known and i not in self._other]
        added = 0
        for i in range(0, len(new_ids), 10):
            for r in self.api.fetch(new_ids[i:i + 10], data.get("id", "")):
                item = from_trade_json(r.get("item") or {}, r.get("listing") or {})
                if not wanted_tab(self.cfg, item.stash_name):
                    self._other[item.key] = item.stash_name or "(no tab name)"
                    continue
                if self.worker.submit(item):
                    added += 1

        if complete:
            removed += self.store.remove_keys(known - current)
            self._other = {k: v for k, v in self._other.items() if k in current}
        self._save_state()

        requeued = 0
        if self.cfg.reprice_after_hours > 0:
            for eid in self.store.stale_ids(self.cfg.reprice_after_hours * 3600):
                self.worker.requeue(eid)
                requeued += 1

        self.last_poll = time.time()
        self.status = self._summary(added, removed, requeued, len(ids), total)
        log.info(self.status)

    def _search_listings(self) -> dict:
        """Search the account's listings including unpriced ones, if the trade site accepts that."""
        if self._sale_type_any is not False:
            try:
                data = self.api.search(account_query(self.cfg.account_name, "any"))
                self._sale_type_any = True
                return data
            except TradeAPIError as exc:
                if exc.status != 400:
                    raise
                log.info("trade site rejected sale_type=any; searching without it")
                self._sale_type_any = False
        return self.api.search(account_query(self.cfg.account_name))

    def tab_counts(self) -> tuple[dict[str, int], dict[str, int]]:
        """({watched tab: items}, {other listed tab: items})."""
        watched: dict[str, int] = {}
        for e in self.store.snapshot():
            if e["source"] == "listed":
                watched[e["stash"] or "(no tab name)"] = watched.get(e["stash"] or "(no tab name)", 0) + 1
        other: dict[str, int] = {}
        for tab in self._other.values():
            other[tab] = other.get(tab, 0) + 1
        return watched, other

    def _summary(self, added: int, removed: int, requeued: int, seen: int, total: int) -> str:
        watched, other = self.tab_counts()
        parts = [f"listings checked {time.strftime('%H:%M')}: {added} new"]
        if removed:
            parts.append(f"{removed} gone")
        if requeued:
            parts.append(f"{requeued} re-pricing")
        if self.cfg.listed_stash_names:
            for name in self.cfg.listed_stash_names:
                n = sum(c for t, c in watched.items() if _norm_tab(t) == _norm_tab(name))
                parts.append(f"'{name}': {n} items")
        if other:
            parts.append("not watched: " + ", ".join(f"'{t}' ({n})" for t, n in sorted(other.items())))
        if seen == 0:
            parts.append("the trade site shows no listings for this account")
        if total > seen:
            parts.append(f"only the first {seen} of your {total} listings are visible to the tool")
        return " · ".join(parts)
