"""EXPERIMENTAL: read your own items that are listed on the trade site.

PoE2 has no API for private stash tabs. Items you list for sale (Merchant tab)
are, however, searchable on the trade site by account name, with full item
data. If you put your dump items in a Merchant tab at a placeholder price
nobody will pay, this source can price the whole tab with no clicking.

Unverified assumptions (check on first use): that the account filter returns
your listings, and that `listing.stash.name` carries the tab name.
"""

from __future__ import annotations

import logging

from ..config import Config
from ..item import Item, from_trade_json
from ..tradeapi import TradeAPI

log = logging.getLogger(__name__)


def fetch_listed_items(api: TradeAPI, cfg: Config) -> list[Item]:
    if not cfg.account_name:
        raise ValueError("set account_name in config.toml (e.g. \"Exile#1234\") to use the listed source")
    body = {
        "query": {
            "status": {"option": "any"},
            "filters": {"trade_filters": {"filters": {"account": {"input": cfg.account_name}}}},
        },
        "sort": {"price": "asc"},
    }
    data = api.search(body)
    ids, total = data.get("result") or [], data.get("total", 0)
    if total > len(ids):
        log.warning("account has %d listings; the trade site only returns the first %d", total, len(ids))
    items: list[Item] = []
    for r in api.fetch(ids, data.get("id", "")):
        item_json, listing = r.get("item") or {}, r.get("listing") or {}
        item = from_trade_json(item_json, listing)
        if cfg.listed_stash_name and item.stash_name != cfg.listed_stash_name:
            continue
        items.append(item)
    log.info("found %d listed items%s", len(items),
             f" in tab {cfg.listed_stash_name!r}" if cfg.listed_stash_name else "")
    return items
