"""Background pricing queue. Items are priced one at a time: the trade site's
rate limits make doing several at once pointless."""

from __future__ import annotations

import logging
import queue
import threading

from .item import Item
from .pricing import Pricer, PriceResult
from .store import Store

log = logging.getLogger(__name__)

VERDICT_COLOR = {"SELL": "\033[92m", "MAYBE": "\033[93m", "CHECK": "\033[91m", "VENDOR": "\033[90m"}
RESET = "\033[0m"


def console_line(item: Item, r: PriceResult) -> str:
    value = f"{r.value_ex:8.1f} ex" if r.value_ex is not None else "       – ex"
    color = VERDICT_COLOR.get(r.verdict, "")
    extra = f" [{r.confidence}, {r.listings} listings]" if r.status == "ok" else (f" ({r.notes[0]})" if r.notes else "")
    return f"{color}{r.verdict:6}{RESET} {value}  {item.display_name}{extra}"


class Worker:
    def __init__(self, pricer: Pricer, store: Store, quiet: bool = False):
        self.pricer, self.store, self.quiet = pricer, store, quiet
        self.q: queue.Queue[int] = queue.Queue()
        self._pending: set[int] = set()
        self._lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, daemon=True, name="pricer")

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def start(self) -> None:
        # Items that were waiting when the program was last closed.
        for eid in self.store.ids_in_state("queued"):
            self._enqueue(eid)
        self.thread.start()

    def _enqueue(self, eid: int) -> None:
        with self._lock:
            if eid in self._pending:
                return
            self._pending.add(eid)
        self.q.put(eid)

    def submit(self, item: Item) -> bool:
        """Add a new item and queue it. False if the item was already known."""
        entry = self.store.add(item)
        if entry is None:
            log.info("already have %s - skipped", item.display_name)
            return False
        if not self.quiet:
            print(f"  queued  {item.display_name}")
        self._enqueue(entry.id)
        return True

    def requeue(self, eid: int) -> None:
        """Price an existing item again (its old result stays visible meanwhile)."""
        if self.store.get(eid) is None:
            return
        self.store.set_state(eid, "queued")
        self._enqueue(eid)

    def requeue_stale_rates(self) -> int:
        """Re-price items whose comparables were converted with a very different
        currency rate than today's (e.g. prices from before a rate bug was fixed)."""
        n = 0
        for eid in self.store.all_ids():
            e = self.store.get(eid)
            if e and e.state == "done" and e.result and self.pricer.rates_changed(e.result):
                self.requeue(eid)
                n += 1
        return n

    def _run(self) -> None:
        self.store.divine_ex = self.pricer.divine_rate() or self.store.divine_ex
        if self.store.divine_ex:
            print(f"1 divine ≈ {self.store.divine_ex:.1f} exalted")
        try:
            chaos = self.pricer.rate("chaos")
            if chaos:
                print(f"1 chaos ≈ {chaos:.2f} exalted")
            stale = self.requeue_stale_rates()
            if stale:
                print(f"re-pricing {stale} item(s) priced with outdated currency rates")
        except Exception:  # never keep the worker from starting
            log.exception("rate check failed")
        while True:
            eid = self.q.get()
            entry = self.store.get(eid)
            if entry is None:  # removed while waiting
                with self._lock:
                    self._pending.discard(eid)
                continue
            self.store.set_state(eid, "pricing")
            try:
                result = self.pricer.price(entry.item)
            except Exception as exc:  # keep the worker alive whatever happens
                log.exception("unexpected error pricing %s", entry.item.display_name)
                result = PriceResult(status="error", verdict="CHECK", notes=[f"internal error: {exc}"])
            self.store.set_state(eid, "done", result)
            with self._lock:
                self._pending.discard(eid)
            rate = self.pricer.cached_rate("divine")
            if rate:
                self.store.divine_ex = rate
            print(console_line(entry.item, result))
