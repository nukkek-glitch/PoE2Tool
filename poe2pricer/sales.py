"""Log of shop items that disappeared from your listings ("probably sold").

The trade API doesn't say *why* a listing vanished: sold, or taken out of the
shop tab into a private tab. Moving it to another listed tab is recognised
(it's still listed). Everything else is logged as a probable sale, and the UI
has a "not sold" button to remove wrong entries.
"""

from __future__ import annotations

import json
import logging
import os
import statistics
import threading
import time
from pathlib import Path

from .item import Item

log = logging.getLogger(__name__)


class SalesLog:
    def __init__(self, path: Path | None):
        self.path = path
        self._lock = threading.Lock()
        self._sales: list[dict] = []
        self.seq = 0  # increases with every recorded sale (the UI pings on change)
        if path and path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self._sales = list(data.get("sales") or [])
                self.seq = int(data.get("seq") or max((s.get("id", 0) for s in self._sales), default=0))
            except (OSError, ValueError, TypeError):
                log.exception("could not read %s - starting a new sales log", path)
                path.replace(path.with_suffix(".broken.json"))

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"seq": self.seq, "sales": self._sales}), encoding="utf-8")
        os.replace(tmp, self.path)

    def record(self, item: Item, market_ex: float | None, gone_at: float | None = None) -> dict:
        gone_at = gone_at or time.time()
        first = item.first_price or {}
        with self._lock:
            self.seq += 1
            sale = {
                "id": self.seq,
                "key": item.key,
                "name": item.display_name,
                "rarity": item.rarity,
                "icon": item.icon,
                "tab": item.stash_name,
                "listed_since": item.listed_since,
                "gone_at": gone_at,
                "days_listed": (gone_at - item.listed_since) / 86400 if item.listed_since else None,
                "first_price": {"amount": first.get("amount"), "currency": first.get("currency"),
                                "ex": first.get("ex")},
                "final_price": {"amount": item.price_amount, "currency": item.price_currency,
                                "ex": item.price_ex},
                "market_ex": market_ex,
            }
            self._sales.append(sale)
            self._save()
            return sale

    def remove(self, sale_id: int) -> bool:
        with self._lock:
            before = len(self._sales)
            self._sales = [s for s in self._sales if s.get("id") != sale_id]
            if len(self._sales) != before:
                self._save()
                return True
            return False

    def last(self) -> dict | None:
        with self._lock:
            return self._sales[-1] if self._sales else None

    def snapshot(self) -> dict:
        with self._lock:
            sales = list(self._sales)
        earned = [s["final_price"]["ex"] for s in sales if (s.get("final_price") or {}).get("ex") is not None]
        days = [s["days_listed"] for s in sales if s.get("days_listed") is not None]
        week = time.time() - 7 * 86400
        return {
            "sales": sorted(sales, key=lambda s: -s.get("gone_at", 0)),
            "summary": {
                "count": len(sales),
                "earned_ex": sum(earned),
                "earned_7d_ex": sum(s["final_price"]["ex"] for s in sales
                                    if s.get("gone_at", 0) >= week and s["final_price"].get("ex") is not None),
                "median_days": statistics.median(days) if days else None,
            },
            "seq": self.seq,
        }
