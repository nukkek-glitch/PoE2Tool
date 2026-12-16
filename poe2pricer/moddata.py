"""Modifier tiers and value ranges from RePoE's PoE2 game-data export.

https://repoe-fork.github.io/poe2/ publishes the game's mod table as JSON: every
affix tier with its value range, required level and the item tags it can roll
on, e.g. "FireResist8: +(41-45)% to Fire Resistance, level 82, armour/ring/
amulet/belt". With it, any modifier line - even from a plain Ctrl+C copy - can
be placed:

* which tier it is (T1 = best tier that can roll on this base) and the level
  that tier needs (feeds the low-tier rule);
* where the value sits in that tier's range (roll quality, "perfect");
* how it compares with the best value possible on this base at this item level
  (`potential`: 1.0 = as good as this modifier can get here).

The raw export is ~13 MB. It's downloaded in the background, reduced to a small
index (cache_dir/moddata.json) and refreshed weekly. Without it the tool works
as before.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path

import requests

from . import __version__
from .item import Item, Mod, roll_quality, strip_markup

log = logging.getLogger(__name__)

BASE_URL = "https://repoe-fork.github.io/poe2"
REFRESH = 7 * 86400
INDEX_VERSION = 2
USER_AGENT = f"poe2pricer/{__version__} (private price-check tool)"
ROLLED_KINDS = ("explicit", "fractured", "desecrated", "crafted")
# A range "(41-45)" or a plain number, in mod text templates.
_TEMPLATE_NUMBER = re.compile(r"\(([+-]?\d+(?:\.\d+)?)-([+-]?\d+(?:\.\d+)?)\)|\d+(?:\.\d+)?")



def _template(line: str) -> tuple[str, list[tuple[float, float]]]:
    """'+(41-45)% to Fire Resistance' -> ('+#% to fire resistance', [(41, 45)]).
    Plain numbers count as fixed ranges."""
    ranges: list[tuple[float, float]] = []

    def repl(m: re.Match) -> str:
        if m.group(0).startswith("("):
            ranges.append((float(m.group(1)), float(m.group(2))))
        else:
            v = float(m.group(0))
            ranges.append((v, v))
        return "#"
    norm = _TEMPLATE_NUMBER.sub(repl, strip_markup(line))
    return " ".join(norm.lower().split()), ranges


def _values(text: str) -> tuple[str, list[float]]:
    """'+43% to Fire Resistance' -> ('+#% to fire resistance', [43])."""
    vals: list[float] = []

    def repl(m: re.Match) -> str:
        vals.append(float(m.group(0)))
        return "#"
    norm = re.sub(r"\d+(?:\.\d+)?", repl, text)
    return " ".join(norm.lower().split()), vals


def build_index(mods_raw: dict, bases_raw: dict) -> dict:
    """Reduce the RePoE export to what's needed: rollable item affixes and base tags."""
    mods = []
    for mid, m in mods_raw.items():
        if m.get("domain") not in ("item", "desecrated") or m.get("generation_type") not in ("prefix", "suffix"):
            continue
        text = m.get("text")
        if not text:
            continue
        spawn = [[s.get("tag"), s.get("weight", 0)] for s in m.get("spawn_weights") or []]
        mods.append({
            "id": mid, "name": m.get("name") or "", "type": m.get("type") or mid,
            "gen": "P" if m["generation_type"] == "prefix" else "S",
            "lvl": int(m.get("required_level") or 0),
            "lines": [_template(line) for line in text.split("\n")],
            "spawn": spawn,
        })
    bases: dict[str, list[str]] = {}
    classes: dict[str, set[str]] = {}
    for b in bases_raw.values():
        if b.get("domain") == "item" and b.get("name") and b.get("release_state", "released") == "released":
            tags = list(b.get("tags") or [])
            bases.setdefault(b["name"], tags)
            if b.get("item_class"):
                key = _class_key(b["item_class"])
                classes[key] = classes[key] & set(tags) if key in classes else set(tags)
    return {"version": INDEX_VERSION, "built": time.time(), "mods": mods, "bases": bases,
            "classes": {k: sorted(v) for k, v in classes.items()}}


def _class_key(item_class: str) -> str:
    """'Body Armours' (clipboard) and 'Body Armour' (game data) -> 'body armour'."""
    k = " ".join(item_class.lower().split())
    return k[:-1] if k.endswith("s") else k


def can_spawn(spawn: list, tags: set[str]) -> bool:
    """PoE rule: the first spawn-weight entry whose tag the base has decides."""
    for tag, weight in spawn:
        if tag in tags:
            return weight > 0
    return False


class ModData:
    def __init__(self, cache_dir: str | Path, session: requests.Session | None = None, index: dict | None = None):
        self.path = Path(cache_dir) / "moddata.json"
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self._lock = threading.Lock()
        self.status = "mod tier data: not loaded"
        self.mods: list[dict] = []
        self.bases: dict[str, set[str]] = {}
        self.classes: dict[str, set[str]] = {}
        self._by_line: dict[str, list[tuple[int, int]]] = {}
        self._by_type: dict[tuple[str, str], list[int]] = {}
        if index is not None:
            self._use(index)

    # ------------------------------------------------------------- loading
    @property
    def ready(self) -> bool:
        return bool(self.mods)

    def load_in_background(self, on_ready=None) -> None:
        def run():
            self.load()
            if self.ready and on_ready:
                try:
                    on_ready()
                except Exception:
                    log.exception("mod data callback failed")
        threading.Thread(target=run, daemon=True, name="moddata").start()

    def load(self) -> None:
        index = self._read_cache()
        if index and time.time() - index.get("built", 0) < REFRESH:
            self._use(index)
            return
        try:
            self.status = "mod tier data: downloading (~13 MB, once a week)…"
            fresh = build_index(self._get("mods.min.json"), self._get("base_items.min.json"))
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(fresh), encoding="utf-8")
            self._use(fresh)
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            log.warning("could not download mod data: %s", exc)
            if index:
                self._use(index)  # a week-old table beats none
                self.status += " (refresh failed, using older data)"
            else:
                self.status = f"mod tier data unavailable: {exc}"

    def _get(self, name: str) -> dict:
        resp = self.session.get(f"{BASE_URL}/{name}", timeout=120)
        resp.raise_for_status()
        return resp.json()

    def _read_cache(self) -> dict | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if data.get("version") == INDEX_VERSION else None
        except (OSError, ValueError):
            return None

    def _use(self, index: dict) -> None:
        by_line: dict[str, list[tuple[int, int]]] = {}
        by_type: dict[tuple[str, str], list[int]] = {}
        mods = index["mods"]
        for i, m in enumerate(mods):
            m["lines"] = [(norm, [tuple(r) for r in ranges]) for norm, ranges in m["lines"]]
            for j, (norm, _) in enumerate(m["lines"]):
                by_line.setdefault(norm, []).append((i, j))
            by_type.setdefault((m["type"], m["gen"]), []).append(i)
        with self._lock:
            self.mods, self._by_line, self._by_type = mods, by_line, by_type
            self.bases = {k: set(v) for k, v in index["bases"].items()}
            self.classes = {k: set(v) for k, v in index.get("classes", {}).items()}
        self.status = f"mod tier data: {len(mods)} affixes, {len(self.bases)} bases"

    # ------------------------------------------------------------ annotate
    def annotate(self, item: Item) -> int:
        """Fill in tier / level / roll where missing, and potential for every rolled
        modifier that can be placed. Returns how many modifiers were placed."""
        if not self.ready:
            return 0
        tags = self.tags_for(item)
        if not tags:
            # Unknown base: without its tags every tier of every item type would fit
            # (body armour life on boots), which makes tiers and potential wrong.
            return 0
        placed = 0
        for mod in item.mods:
            if mod.kind in ROLLED_KINDS and self._place(mod, tags, item.ilvl):
                placed += 1
        return placed

    def tags_for(self, item: Item) -> set[str]:
        tags = self.bases.get(item.base_type) or self.bases.get(item.type_line)
        if not tags and item.type_line:
            # Magic items: "Sapphire Ring of the Whelpling" contains the base name.
            names = [n for n in self.bases if len(n) > 4 and n in item.type_line]
            tags = self.bases[max(names, key=len)] if names else None
        if not tags and item.item_class:
            tags = self.classes.get(_class_key(item.item_class))  # tags all bases of the class share
        return tags or set()

    def _place(self, mod: Mod, tags: set[str], ilvl: int | None) -> bool:
        norm, values = _values(mod.text)
        cands = self._by_line.get(norm)
        if not cands or not values:
            return False
        fits = []
        for i, j in cands:
            m = self.mods[i]
            if tags and not can_spawn(m["spawn"], tags):
                continue
            ranges = m["lines"][j][1]
            if len(ranges) != len(values):
                continue
            if all(min(abs(lo), abs(hi)) - 1e-6 <= abs(v) <= max(abs(lo), abs(hi)) + 1e-6
                   for v, (lo, hi) in zip(values, ranges)):
                fits.append((len(m["lines"]) > 1, -m["lvl"], i, j))
        if not fits:
            return False
        _, _, i, j = min(fits)  # prefer single-line affixes, then the higher tier
        m = self.mods[i]
        family = [k for k in self._by_type.get((m["type"], m["gen"]), [])
                  if (not tags or can_spawn(self.mods[k]["spawn"], tags))
                  and len(self.mods[k]["lines"]) > j and self.mods[k]["lines"][j][0] == norm]
        family.sort(key=lambda k: -self.mods[k]["lvl"])
        if not mod.tier:
            rank = family.index(i) + 1 if i in family else None
            mod.tier = f"{m['gen']}{rank}" if rank else m["gen"]
        if mod.level is None:
            mod.level = m["lvl"]
        if not mod.affix:
            mod.affix = m["name"]
        ranges = m["lines"][j][1]
        if mod.roll is None:
            rolls = [r for r in (roll_quality(v, lo, hi) for v, (lo, hi) in zip(values, ranges)) if r is not None]
            mod.roll = sum(rolls) / len(rolls) if rolls else None
        # Best value this modifier can have on this base at this item level.
        reachable = [k for k in family if ilvl is None or self.mods[k]["lvl"] <= ilvl] or family
        if reachable:
            best = self.mods[reachable[0]]["lines"][j][1]
            ratios = [abs(v) / max(abs(lo), abs(hi)) for v, (lo, hi) in zip(values, best) if max(abs(lo), abs(hi)) > 0]
            if ratios:
                mod.potential = min(1.0, sum(ratios) / len(ratios))
                mod.best = " to ".join(f"{max(abs(lo), abs(hi)):g}" for lo, hi in best)
            mod.tiers = len(family)
        return True
