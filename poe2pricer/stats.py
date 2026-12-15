"""Map modifier text to trade stat ids using /api/trade2/data/stats.

The catalogue looks like:
    {"result": [{"id": "explicit", "label": "Explicit",
                 "entries": [{"id": "explicit.stat_3299347043", "text": "+# to maximum Life", "type": "explicit"}, ...]},
                ...]}
Matching works by replacing every number in both texts with '#'.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .item import Item, Mod

_NUM = re.compile(r"[+-]?\d+(?:\.\d+)?")
_NUM_OR_HASH = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|#)")
_LOCAL = re.compile(r"\s*\(local\)\s*$", re.I)

_SWAPS = [("increased", "reduced"), ("more", "less")]


def normalize(text: str) -> str:
    t = text.replace("\n", " ")
    t = _NUM_OR_HASH.sub("#", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def numbers(text: str) -> list[float]:
    return [float(x) for x in _NUM.findall(text)]


@dataclass
class StatEntry:
    id: str
    text: str
    group: str
    local: bool


@dataclass
class StatMatch:
    stat_id: str
    value: float | None
    entry: StatEntry
    mod: Mod


class StatCatalog:
    def __init__(self, data: dict):
        self._by_text: dict[str, list[StatEntry]] = {}
        self._by_id: dict[str, StatEntry] = {}
        for group in data.get("result", []):
            gid = group.get("id", "")
            for e in group.get("entries", []):
                if "option" in e:
                    continue  # option-based stats ("Allocates #") need special handling; skip
                text = e.get("text", "")
                local = bool(_LOCAL.search(text))
                entry = StatEntry(id=e["id"], text=text, group=gid, local=local)
                self._by_id[entry.id] = entry
                key = normalize(_LOCAL.sub("", text))
                self._by_text.setdefault(key, []).append(entry)

    def __len__(self) -> int:
        return len(self._by_id)

    def get(self, stat_id: str) -> StatEntry | None:
        return self._by_id.get(stat_id)

    def find_pseudo(self, *texts: str, known_id: str = "") -> StatEntry | None:
        """Find a pseudo stat by its exact (normalised) text, or by a known id.

        Exact matching matters: "+#% total Elemental Resistance" (the sum) and
        "# total Elemental Resistances" (how many resistance mods) differ by one letter.
        """
        if known_id and known_id in self._by_id:
            return self._by_id[known_id]
        wanted = {normalize(t) for t in texts}
        for e in self._by_id.values():
            if e.group == "pseudo" and normalize(e.text) in wanted:
                return e
        return None

    def total_resistance_pseudo(self) -> StatEntry | None:
        return self.find_pseudo("+#% total Elemental Resistance", "+#% total to Elemental Resistances",
                                known_id="pseudo.pseudo_total_elemental_resistance")

    def total_life_pseudo(self) -> StatEntry | None:
        return self.find_pseudo("+# total maximum Life", known_id="pseudo.pseudo_total_life")

    def match(self, mod: Mod, prefer_local: bool) -> StatMatch | None:
        vals = numbers(mod.text)
        value = sum(vals) / len(vals) if vals else None  # trade averages "Adds # to #" stats

        if mod.stat_id and mod.stat_id in self._by_id:
            return StatMatch(mod.stat_id, value, self._by_id[mod.stat_id], mod)

        norm = normalize(mod.text)
        candidates = self._by_text.get(norm, [])
        negate = False
        if not candidates:
            for a, b in _SWAPS:
                for x, y in ((a, b), (b, a)):
                    if re.search(rf"\b{x}\b", norm):
                        alt = re.sub(rf"\b{x}\b", y, norm)
                        if alt in self._by_text:
                            candidates, negate = self._by_text[alt], True
                            break
                if candidates:
                    break
        if not candidates:
            return None

        groups = {"fractured": ["fractured", "explicit"], "crafted": ["crafted", "explicit"],
                  "desecrated": ["desecrated", "explicit"]}.get(mod.kind, [mod.kind, "explicit"])
        pool: list[StatEntry] = []
        for g in groups:
            pool = [c for c in candidates if c.group == g]
            if pool:
                break
        if not pool:
            pool = [c for c in candidates if c.group != "pseudo"] or candidates
        local_pool = [c for c in pool if c.local == prefer_local]
        entry = (local_pool or pool)[0]
        if negate and value is not None:
            value = -value
        return StatMatch(entry.id, value, entry, mod)


# ------------------------------------------------------------------ pseudo aggregation
_RES_SINGLE = re.compile(r"^#% to (fire|cold|lightning) resistance$")
_RES_DUAL = re.compile(r"^#% to (fire|cold|lightning) and (fire|cold|lightning) resistances$")
_RES_ALL = re.compile(r"^#% to all elemental resistances$")
_LIFE = re.compile(r"^# to maximum life$")


def pseudo_totals(item: Item) -> tuple[float, float, set[int]]:
    """Return (total elemental resistance, total maximum life, ids of mods folded into them)."""
    res = life = 0.0
    folded: set[int] = set()
    for mod in item.mods:
        if mod.kind not in ("implicit", "explicit", "crafted", "fractured", "desecrated", "rune"):
            continue
        norm = normalize(mod.text)
        vals = numbers(mod.text)
        if not vals:
            continue
        v = vals[0]
        if _RES_SINGLE.match(norm):
            res += v
        elif _RES_DUAL.match(norm):
            res += 2 * v
        elif _RES_ALL.match(norm):
            res += 3 * v
        elif _LIFE.match(norm):
            life += v
        else:
            continue
        folded.add(id(mod))
    return res, life, folded
