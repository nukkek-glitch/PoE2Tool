"""Dump-tab monitoring through your own trade listings.

PoE2 has no API for private stash tabs. Items in a stash tab that is listed on
the trade site (a public premium tab with a price note, or a Merchant tab) are,
however, searchable by account name with full item data: icon, size, position
in the tab and the tab's name. So a listed "dump" tab can be watched:

* every `listed_poll_minutes`, one search finds all your listings, and all of
  them are fetched (10 per request), so moved items get their new position;
* new items are priced; items that disappeared (vendored, moved) are dropped;
* listed tabs that aren't dump tabs are your shop: same treatment, and items
  that disappear from there are logged as (probable) sales;
* prices older than `reprice_after_hours` are refreshed.

Note: the trade site indexes changes with a delay of a few minutes, and a
search returns at most 100 ids.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ..config import Config
from ..item import Item, from_trade_json
from ..tradeapi import TradeAPI, TradeAPIError

if TYPE_CHECKING:
    from ..__main__ import Worker
    from ..sales import SalesLog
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


def _parse_time(iso: str) -> float | None:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if iso else None
    except ValueError:
        return None


class ListedPoller:
    """Every check reads all of your listings (one search, plus one fetch per 10 items):

    * items in dump tabs (listed_stash_names) -> source "listed", priced;
    * items in shop tabs (shop_stash_names, or every other listed tab) -> source "shop",
      priced to compare with your asking price; disappearing ones go to the sales log;
    * position, tab and price of known items are refreshed, items that left are removed.

    Nothing is removed while the trade site returns only part of your listings
    (more than 100), because "not seen" wouldn't mean "gone" then.
    """

    def __init__(self, api: TradeAPI, cfg: Config, store: "Store", worker: "Worker",
                 sales: "SalesLog | None" = None, on_sale=None):
        self.api, self.cfg, self.store, self.worker = api, cfg, store, worker
        self.sales, self.on_sale = sales, on_sale
        self.trigger = threading.Event()
        self.status = "dump tab: not checked yet"
        self.last_poll: float | None = None
        # Remembered across restarts (and across Clear): when each listing was first
        # seen and at what price, plus the tabs your listings were in last time.
        self._state_path = Path(cfg.cache_dir) / "listed-state.json"
        self._seen, self._tabs = self._load_state()
        self._sale_type_any: bool | None = None  # unknown until the first search
        self.thread = threading.Thread(target=self._run, daemon=True, name="listed-poller")

    # ------------------------------------------------------------ state file
    def _load_state(self) -> tuple[dict[str, dict], dict[str, int]]:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            seen = {str(k): dict(v) for k, v in (data.get("seen") or {}).items()}
            tabs = {str(k): int(v) for k, v in (data.get("tabs") or {}).items()}
            return seen, tabs
        except (OSError, ValueError, AttributeError, TypeError):
            return {}, {}

    def _save_state(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(json.dumps({"seen": self._seen, "tabs": self._tabs}), encoding="utf-8")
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
    def classify(self, tab: str) -> str | None:
        """"listed" (dump tab), "shop" or None (ignored)."""
        if wanted_tab(self.cfg, tab):
            return "listed"
        if self.cfg.shop_stash_names:
            return "shop" if _norm_tab(tab) in {_norm_tab(t) for t in self.cfg.shop_stash_names} else None
        return "shop" if self.cfg.listed_stash_names else None

    def _to_ex(self, amount: float | None, currency: str) -> float | None:
        if amount is None or not currency:
            return None
        rate = getattr(self.worker.pricer, "rate", None)
        try:
            r = rate(currency) if rate else None
        except Exception:
            r = None
        return amount * r if r else None

    def poll_once(self) -> None:
        self.status = "checking your listings…"
        data = self._search_listings()
        ids: list[str] = data.get("result") or []
        total = data.get("total", len(ids))
        complete = total <= len(ids)
        fetched = self.api.fetch(ids, data.get("id", "")) if ids else []

        now = time.time()
        tabs: dict[str, int] = {}
        listed_keys: set[str] = set()      # every item still listed, in any tab
        keep: list[Item] = []
        for r in fetched:
            item = from_trade_json(r.get("item") or {}, r.get("listing") or {})
            tab = item.stash_name or "(no tab name)"
            tabs[tab] = tabs.get(tab, 0) + 1
            listed_keys.add(item.key)
            kind = self.classify(item.stash_name)
            if kind is None:
                continue
            item.source = kind
            item.price_ex = self._to_ex(item.price_amount, item.price_currency)
            seen = self._seen.get(item.key)
            if seen is None:
                indexed = _parse_time(item.indexed)
                seen = {"since": min(now, indexed) if indexed else now,
                        "amount": item.price_amount, "currency": item.price_currency, "ex": item.price_ex}
                self._seen[item.key] = seen
            item.listed_since = seen["since"]
            item.first_price = {"amount": seen.get("amount"), "currency": seen.get("currency"), "ex": seen.get("ex")}
            keep.append(item)

        before = {e.item.key: e for e in self.store.entries(("listed", "shop"))}
        new_ids = self.store.upsert_listings(keep)
        for eid in new_ids:
            self.worker.requeue(eid)
        self.store.remove_copies_of(keep)

        kept = {it.key for it in keep}
        gone, sold = set(), []
        for key, e in before.items():
            if key in kept:
                continue
            if key in listed_keys:
                gone.add(key)               # still listed, but in a tab we don't show now
            elif complete:
                gone.add(key)               # vendored, sold, or moved to a private tab
                if e.item.source == "shop":
                    sold.append(e)
        removed = self.store.remove_keys(gone)
        for e in sold:
            if self.sales:
                sale = self.sales.record(e.item, e.result.value_ex if e.result else None, now)
                if self.on_sale:
                    self.on_sale(sale)

        self._tabs = tabs
        if complete:
            self._seen = {k: v for k, v in self._seen.items() if k in listed_keys}
        self._save_state()

        requeued = 0
        if self.cfg.reprice_after_hours > 0:
            for eid in self.store.stale_ids(self.cfg.reprice_after_hours * 3600):
                self.worker.requeue(eid)
                requeued += 1

        self.last_poll = time.time()
        self.status = self._summary(len(new_ids), removed - len(sold), len(sold), requeued, len(ids), total)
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
        """({dump/shop tab: items}, {ignored listed tab: items}) as of the last check."""
        shown = {t: n for t, n in self._tabs.items() if self.classify(t)}
        other = {t: n for t, n in self._tabs.items() if not self.classify(t)}
        return shown, other

    def _summary(self, added: int, removed: int, sold: int, requeued: int, seen: int, total: int) -> str:
        parts = [f"listings checked {time.strftime('%H:%M')}: {added} new"]
        if removed:
            parts.append(f"{removed} gone")
        if sold:
            parts.append(f"{sold} sold?")
        if requeued:
            parts.append(f"{requeued} re-pricing")
        dump = {t: n for t, n in self._tabs.items() if self.classify(t) == "listed"}
        shop = sum(n for t, n in self._tabs.items() if self.classify(t) == "shop")
        if self.cfg.listed_stash_names:
            for name in self.cfg.listed_stash_names:
                n = sum(c for t, c in dump.items() if _norm_tab(t) == _norm_tab(name))
                parts.append(f"'{name}': {n} items")
        if shop:
            parts.append(f"shop: {shop} items")
        other = {t: n for t, n in self._tabs.items() if not self.classify(t)}
        if other:
            parts.append("ignored: " + ", ".join(f"'{t}' ({n})" for t, n in sorted(other.items())))
        if seen == 0:
            parts.append("the trade site shows no listings for this account")
        if total > seen:
            parts.append(f"only the first {seen} of your {total} listings are visible - nothing is removed meanwhile")
        return " · ".join(parts)
