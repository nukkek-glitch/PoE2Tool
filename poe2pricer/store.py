"""Thread-safe store of items and their prices, shared by the worker, the poller and the web UI.

Saved to disk after every change, so results survive restarts: dump items, come back later.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .item import Item, Mod
from .pricing import PriceResult, suggest_listing

# Fields that come from the listing and may change while the item stays listed.
LISTING_FIELDS = ("source", "stash_name", "x", "y", "w", "h", "indexed", "note", "icon",
                  "price_amount", "price_currency", "price_ex", "listed_since", "first_price")

log = logging.getLogger(__name__)


@dataclass
class Entry:
    id: int
    item: Item
    added: float = field(default_factory=time.time)
    state: str = "queued"           # queued | pricing | done
    result: PriceResult | None = None

    def to_dict(self, divine_ex: float | None = None) -> dict:
        it = self.item
        return {
            "id": self.id,
            "key": it.key,
            "source": it.source,
            "name": it.display_name,
            "item_name": it.name,
            "type_line": it.type_line,
            "rarity": it.rarity,
            "item_class": it.item_class,
            "ilvl": it.ilvl,
            "quality": it.quality,
            "stack_size": it.stack_size,
            "identified": it.identified,
            "corrupted": it.corrupted,
            "properties": it.properties,
            "requirements": it.requirements,
            "mods": [{"text": m.text, "kind": m.kind, "tier": m.tier, "level": m.level, "roll": m.roll,
                      "potential": m.potential, "best": m.best, "tiers": m.tiers} for m in it.mods],
            "rolls": it.roll_summary(),
            "note": it.note,
            "icon": it.icon,
            "w": it.w, "h": it.h, "x": it.x, "y": it.y,
            "stash": it.stash_name,
            "indexed": it.indexed,
            "price_amount": it.price_amount,
            "price_currency": it.price_currency,
            "price_ex": it.price_ex,
            "listed_since": it.listed_since,
            "first_price": it.first_price,
            "suggested": suggest_listing(self.result, divine_ex),
            "added": self.added,
            "state": self.state,
            "result": self.result.to_dict() if self.result else None,
        }

    def to_json(self) -> dict:
        return {"id": self.id, "added": self.added, "state": self.state,
                "item": asdict(self.item), "result": self.result.to_dict() if self.result else None}

    @classmethod
    def from_json(cls, d: dict) -> "Entry":
        raw = dict(d["item"])
        raw["mods"] = [Mod(**m) for m in raw.get("mods", [])]
        item = Item(**{k: v for k, v in raw.items() if k in Item.__dataclass_fields__})
        result = PriceResult.from_dict(d["result"]) if d.get("result") else None
        state = d.get("state", "done")
        if state == "pricing":
            state = "queued"  # interrupted mid-price last time
        return cls(id=d["id"], item=item, added=d.get("added", time.time()), state=state, result=result)


class Store:
    def __init__(self, path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._entries: dict[int, Entry] = {}
        self._by_key: dict[str, int] = {}
        self._next = 1
        self.path = path
        self.divine_ex: float | None = None
        if path and path.exists():
            self._load()

    # ---------------------------------------------------------------- persistence
    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            for d in data.get("entries", []):
                e = Entry.from_json(d)
                self._entries[e.id] = e
                self._by_key[e.item.key] = e.id
            self._next = max(self._entries, default=0) + 1
            log.info("loaded %d saved items from %s", len(self._entries), self.path)
        except Exception:  # a corrupt file must not stop the tool; keep a copy for inspection
            log.exception("could not read %s - starting empty", self.path)
            self.path.replace(self.path.with_suffix(".broken.json"))

    def _save_locked(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"entries": [e.to_json() for e in self._entries.values()]}), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---------------------------------------------------------------- changes
    def add(self, item: Item) -> Entry | None:
        """Add an item unless the same item (trade id, or identical clipboard text) is already here."""
        with self._lock:
            if item.key in self._by_key:
                return None
            entry = Entry(id=self._next, item=item)
            self._entries[entry.id] = entry
            self._by_key[item.key] = entry.id
            self._next += 1
            self._save_locked()
            return entry

    def upsert_listings(self, items: list[Item]) -> list[int]:
        """Add listed items, or refresh position / tab / price of ones already here.
        Saves once. Returns the ids of the new entries."""
        new: list[int] = []
        with self._lock:
            for it in items:
                eid = self._by_key.get(it.key)
                if eid is not None:
                    old = self._entries[eid].item
                    for f in LISTING_FIELDS:
                        setattr(old, f, getattr(it, f))
                    continue
                entry = Entry(id=self._next, item=it)
                self._entries[entry.id] = entry
                self._by_key[it.key] = entry.id
                self._next += 1
                new.append(entry.id)
            self._save_locked()
        return new

    def entries(self, sources: tuple[str, ...]) -> list[Entry]:
        with self._lock:
            return [e for e in self._entries.values() if e.item.source in sources]

    def remove_copies_of(self, items: list[Item]) -> int:
        """Drop Ctrl+C copies of items that are now known from the trade site."""
        sigs = {it.signature() for it in items}
        with self._lock:
            dupes = [i for i, e in self._entries.items()
                     if e.item.source == "clipboard" and e.item.signature() in sigs]
            for i in dupes:
                self._by_key.pop(self._entries.pop(i).item.key, None)
            if dupes:
                self._save_locked()
            return len(dupes)

    def get(self, entry_id: int) -> Entry | None:
        with self._lock:
            return self._entries.get(entry_id)

    def set_state(self, entry_id: int, state: str, result: PriceResult | None = None) -> None:
        with self._lock:
            e = self._entries.get(entry_id)
            if e:
                e.state = state
                if result is not None:
                    e.result = result
                if state != "pricing":
                    self._save_locked()

    def update_items(self, fn) -> int:
        """Apply fn(item) -> bool to every stored item; save if any returned True."""
        with self._lock:
            changed = sum(bool(fn(e.item)) for e in self._entries.values())
            if changed:
                self._save_locked()
        return changed

    def remove(self, entry_id: int) -> None:
        with self._lock:
            e = self._entries.pop(entry_id, None)
            if e:
                self._by_key.pop(e.item.key, None)
                self._save_locked()

    def remove_keys(self, keys: set[str]) -> int:
        with self._lock:
            n = 0
            for k in keys:
                eid = self._by_key.pop(k, None)
                if eid is not None and self._entries.pop(eid, None):
                    n += 1
            if n:
                self._save_locked()
            return n

    def clear(self, source: str | None = None) -> None:
        """Remove items of one source, or (None) everything except your shop listings,
        which the poller would bring back anyway."""
        with self._lock:
            for eid in [i for i, e in self._entries.items()
                        if ((e.item.source == source) if source else e.item.source != "shop")]:
                self._by_key.pop(self._entries.pop(eid).item.key, None)
            self._save_locked()

    # ---------------------------------------------------------------- queries
    def keys(self, source: str) -> set[str]:
        with self._lock:
            return {e.item.key for e in self._entries.values() if e.item.source == source}

    def ids_in_state(self, state: str) -> list[int]:
        with self._lock:
            return [i for i, e in self._entries.items() if e.state == state]

    def stale_ids(self, max_age_s: float) -> list[int]:
        cutoff = time.time() - max_age_s
        with self._lock:
            return [i for i, e in self._entries.items()
                    if e.state == "done" and e.result is not None and e.result.priced_at < cutoff]

    def all_ids(self) -> list[int]:
        with self._lock:
            return list(self._entries)

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [e.to_dict(self.divine_ex) for e in self._entries.values()]
