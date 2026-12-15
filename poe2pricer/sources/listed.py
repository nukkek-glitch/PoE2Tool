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

import logging
import threading
import time
from typing import TYPE_CHECKING

from ..config import Config
from ..item import Item, from_trade_json
from ..tradeapi import TradeAPI, TradeAPIError

if TYPE_CHECKING:
    from ..__main__ import Worker
    from ..store import Store

log = logging.getLogger(__name__)
MAX_IDS = 100


def account_query(account: str) -> dict:
    return {
        "query": {
            "status": {"option": "any"},
            "stats": [{"type": "and", "filters": []}],
            "filters": {"trade_filters": {"filters": {"account": {"input": account}}}},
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


def wanted_tab(cfg: Config, tab: str) -> bool:
    return not cfg.listed_stash_names or tab in cfg.listed_stash_names


class ListedPoller:
    def __init__(self, api: TradeAPI, cfg: Config, store: "Store", worker: "Worker"):
        self.api, self.cfg, self.store, self.worker = api, cfg, store, worker
        self.trigger = threading.Event()
        self.status = "dump tab: not checked yet"
        self.last_poll: float | None = None
        self._other_tabs: set[str] = set()   # listed ids in tabs we don't watch: don't refetch them
        self.thread = threading.Thread(target=self._run, daemon=True, name="listed-poller")

    def start(self) -> None:
        self.thread.start()

    def poll_now(self) -> None:
        self.trigger.set()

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

    def poll_once(self) -> None:
        self.status = "checking your listings…"
        data = self.api.search(account_query(self.cfg.account_name))
        ids: list[str] = data.get("result") or []
        total = data.get("total", len(ids))
        complete = total <= len(ids)

        known = self.store.keys("listed")
        new_ids = [i for i in ids if i not in known and i not in self._other_tabs]
        added = 0
        for i in range(0, len(new_ids), 10):
            for r in self.api.fetch(new_ids[i:i + 10], data.get("id", "")):
                item = from_trade_json(r.get("item") or {}, r.get("listing") or {})
                if not wanted_tab(self.cfg, item.stash_name):
                    self._other_tabs.add(item.key)
                    continue
                if self.worker.submit(item):
                    added += 1

        removed = 0
        if complete:
            gone = known - set(ids)
            removed = self.store.remove_keys(gone)
            self._other_tabs &= set(ids)

        requeued = 0
        if self.cfg.reprice_after_hours > 0:
            for eid in self.store.stale_ids(self.cfg.reprice_after_hours * 3600):
                self.worker.requeue(eid)
                requeued += 1

        self.last_poll = time.time()
        parts = [f"dump tab checked {time.strftime('%H:%M')}: {added} new"]
        if removed:
            parts.append(f"{removed} gone")
        if requeued:
            parts.append(f"{requeued} re-pricing")
        if not complete:
            parts.append(f"only the first {len(ids)} of your {total} listings are visible to the tool")
        self.status = ", ".join(parts)
        log.info(self.status)
