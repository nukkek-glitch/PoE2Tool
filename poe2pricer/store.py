"""Thread-safe store of items and their prices, shared by the worker and the web UI."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from .item import Item
from .pricing import PriceResult


@dataclass
class Entry:
    id: int
    item: Item
    added: float = field(default_factory=time.time)
    state: str = "queued"           # queued | pricing | done
    result: PriceResult | None = None

    def to_dict(self) -> dict:
        it = self.item
        return {
            "id": self.id,
            "name": it.display_name,
            "rarity": it.rarity,
            "item_class": it.item_class,
            "ilvl": it.ilvl,
            "corrupted": it.corrupted,
            "mods": [m.text for m in it.mods if m.kind != "implicit"],
            "stash": it.stash_name,
            "added": self.added,
            "state": self.state,
            "result": self.result.to_dict() if self.result else None,
        }


class Store:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[int, Entry] = {}
        self._keys: set[str] = set()
        self._next = 1
        self.divine_ex: float | None = None

    def add(self, item: Item) -> Entry | None:
        """Add an item unless the identical item text was already added."""
        with self._lock:
            if item.key in self._keys:
                return None
            self._keys.add(item.key)
            entry = Entry(id=self._next, item=item)
            self._entries[entry.id] = entry
            self._next += 1
            return entry

    def set_state(self, entry_id: int, state: str, result: PriceResult | None = None) -> None:
        with self._lock:
            e = self._entries.get(entry_id)
            if e:
                e.state = state
                if result is not None:
                    e.result = result

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._keys.clear()

    def remove(self, entry_id: int) -> None:
        with self._lock:
            e = self._entries.pop(entry_id, None)
            if e:
                self._keys.discard(e.item.key)

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [e.to_dict() for e in self._entries.values()]
