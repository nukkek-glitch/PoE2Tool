"""Item model plus parsers for the two input formats:

* the text PoE2 puts on the clipboard when you hover an item and press Ctrl+C
  (or Ctrl+Alt+C for the "advanced" version with tiers and roll ranges);
* the item JSON returned by the trade site's fetch endpoint.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

MOD_KINDS = ("implicit", "explicit", "rune", "enchant", "crafted", "fractured", "desecrated")

# Trailing "(implicit)" / "(rune)" ... markers on clipboard mod lines.
_KIND_SUFFIX = re.compile(r"\s*\((implicit|rune|enchant|crafted|fractured|desecrated)\)\s*$", re.I)
# Advanced copy: "+29(25-29) to maximum Life" -> "+29 to maximum Life".
_ROLL_RANGE = re.compile(r"\((?:[+-]?\d+(?:\.\d+)?)-(?:[+-]?\d+(?:\.\d+)?)\)")
# The same, capturing value and range: "29(25-29)".
_VALUE_RANGE = re.compile(r"([+-]?\d+(?:\.\d+)?)\(([+-]?\d+(?:\.\d+)?)-([+-]?\d+(?:\.\d+)?)\)")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
PERFECT_ROLL = 0.999


def roll_quality(value: float, lo: float, hi: float) -> float | None:
    """0..1 position of value in [lo, hi], by magnitude (bigger = better; "reduced" mods are
    stored as negative numbers but shown as positive). None for fixed values or a mismatch."""
    lo, hi = sorted((abs(lo), abs(hi)))
    v = abs(value)
    if hi - lo < 1e-9:
        return 1.0 if abs(v - hi) < 1e-9 else None  # fixed value: it can't roll better
    q = (v - lo) / (hi - lo)
    if q < -0.02 or q > 1.02:  # value outside its range: units differ, don't guess
        return None
    return min(1.0, max(0.0, q))


def _mean(vals: list[float]) -> float | None:
    return sum(vals) / len(vals) if vals else None


# "Key: value" property lines ("Armour: 120 (augmented)", "Requires: Level 52", ...).
_PROPERTY = re.compile(r"^[A-Z][A-Za-z' ]{1,40}: ")
# Trade JSON markup: "[Resistances|Fire Resistance]" -> "Fire Resistance", "[Life]" -> "Life".
_MARKUP_PIPE = re.compile(r"\[([^\[\]|]+)\|([^\[\]]+)\]")
_MARKUP_PLAIN = re.compile(r"\[([^\[\]|]+)\]")

FRAME_TYPES = {0: "Normal", 1: "Magic", 2: "Rare", 3: "Unique", 4: "Gem", 5: "Currency",
               6: "Divination Card", 9: "Relic"}

# Item classes whose armour/weapon mods are "local" (apply to the item itself).
_LOCAL_CLASS_WORDS = ("sword", "axe", "mace", "bow", "crossbow", "staff", "quarterstaff", "wand",
                      "sceptre", "spear", "flail", "claw", "dagger", "talisman", "body armour",
                      "helmet", "gloves", "boots", "shield", "buckler", "focus", "foci")


@dataclass
class Mod:
    text: str
    kind: str = "explicit"
    stat_id: str | None = None  # known exactly when the item came from the trade API
    # Affix that produced this line, when known (trade data, or Ctrl+Alt+C advanced copy):
    affix: str = ""             # affix name, e.g. "Hale"
    tier: str = ""              # as the game/trade site labels it, e.g. "P6", "S4"
    level: int | None = None    # item level the affix tier requires: higher = better tier
    # Where the rolled value sits in its tier's range: 0 = worst, 1 = perfect.
    # Known for trade items (magnitudes) and Ctrl+Alt+C copies ("+29(25-29) ...").
    roll: float | None = None
    # From the game's mod table (moddata.py): value / best value possible on this
    # base at this item level (1.0 = top of the best reachable tier), that best
    # value as text, and how many tiers this modifier has on this base.
    potential: float | None = None
    best: str = ""
    tiers: int | None = None


@dataclass
class Item:
    raw: str = ""
    source: str = "clipboard"
    item_class: str = ""
    rarity: str = ""
    name: str = ""           # unique/rare name ("" for normal/magic/currency)
    type_line: str = ""      # what the game shows as the base line (magic items include affix words)
    base_type: str = ""      # resolved base type; may be filled in later from the items catalog
    ilvl: int | None = None
    quality: int | None = None
    gem_level: int | None = None
    stack_size: int = 1
    identified: bool = True
    corrupted: bool = False
    mods: list[Mod] = field(default_factory=list)
    note: str = ""           # "~price 5 exalted" if present
    properties: list[str] = field(default_factory=list)   # "Spirit: 143", "Armour: 210" ... for tooltips
    requirements: str = ""
    # Only known for items read from the trade site:
    item_id: str = ""
    icon: str = ""
    w: int = 1
    h: int = 1
    stash_name: str = ""
    x: int | None = None
    y: int | None = None
    indexed: str = ""        # when the listing was indexed
    price_amount: float | None = None   # your listing's price
    price_currency: str = ""
    price_ex: float | None = None       # ... in exalted, at the last check
    listed_since: float | None = None   # first time the tool saw this listing (epoch seconds)
    first_price: dict | None = None     # {"amount", "currency", "ex"} when first seen

    @property
    def key(self) -> str:
        if self.item_id:
            return self.item_id
        return hashlib.sha1(self.raw.encode("utf-8")).hexdigest()[:16]

    def roll_summary(self) -> dict:
        """Perfect-roll counts over the rolled (non-implicit) modifiers."""
        rolled = [m for m in self.mods if m.kind in ("explicit", "fractured", "desecrated", "crafted")]
        known = [m for m in rolled if m.roll is not None]
        perfect = sum(1 for m in known if m.roll >= PERFECT_ROLL)
        return {"rolled": len(rolled), "known": len(known), "perfect": perfect,
                # every rolled modifier known and perfect, and at least two of them
                "unicorn": len(rolled) >= 2 and len(known) == len(rolled) and perfect == len(rolled)}

    def signature(self) -> tuple:
        """What identifies the same physical item whether copied with Ctrl+C or read from
        the trade site (which share no id)."""
        mods = sorted(" ".join(m.text.lower().split()) for m in self.mods
                      if m.kind in ("explicit", "fractured", "desecrated", "crafted"))
        return (self.rarity, self.name, self.type_line, self.ilvl, self.stack_size, tuple(mods))

    @property
    def display_name(self) -> str:
        base = self.base_type or self.type_line
        if self.name and self.name != base:
            label = f"{self.name}, {base}"
        else:
            label = self.type_line or base
        if self.stack_size > 1:
            label = f"{self.stack_size} x {label}"
        return label

    @property
    def has_local_mods(self) -> bool:
        cls = self.item_class.lower()
        return any(w in cls for w in _LOCAL_CLASS_WORDS)

    def mods_of(self, *kinds: str) -> list[Mod]:
        return [m for m in self.mods if m.kind in kinds]


def strip_markup(text: str) -> str:
    text = _MARKUP_PIPE.sub(r"\2", text)
    return _MARKUP_PLAIN.sub(r"\1", text)


def _to_int(text: str) -> int | None:
    m = re.search(r"-?\d[\d,]*", text)
    return int(m.group(0).replace(",", "")) if m else None


# --------------------------------------------------------------------------- clipboard
def parse_clipboard(text: str) -> Item | None:
    """Parse the text PoE2 copies for an item. Returns None for anything else."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text.startswith("Item Class:"):
        return None
    sections = [[ln.strip() for ln in sec.split("\n") if ln.strip()]
                for sec in re.split(r"\n-{4,}\n?", text)]
    sections = [s for s in sections if s]
    header = sections[0]
    item = Item(raw=text, source="clipboard")
    names: list[str] = []
    for line in header:
        if line.startswith("Item Class:"):
            item.item_class = line.split(":", 1)[1].strip()
        elif line.startswith("Rarity:"):
            item.rarity = line.split(":", 1)[1].strip()
        else:
            names.append(line)
    if len(names) >= 2:
        item.name, item.type_line = names[0], names[1]
    elif names:
        item.type_line = names[0]
    if item.rarity in ("Rare", "Unique"):
        item.base_type = item.type_line

    for section in sections[1:]:
        affix: dict | None = None
        for line in section:
            header = _AFFIX_HEADER.match(line)
            if header:
                affix = header.groupdict()
                continue
            before = len(item.mods)
            _parse_body_line(item, line)
            if affix and len(item.mods) > before:
                mod = item.mods[-1]
                mod.affix = affix.get("name") or ""
                side = (affix.get("side") or "").strip().lower()
                if affix.get("tier"):
                    mod.tier = f"{'P' if side == 'prefix' else 'S' if side == 'suffix' else ''}{affix['tier']}"
    return item


# Advanced copy (Ctrl+Alt+C) affix header, e.g.
#   { Prefix Modifier "Hale" (Tier: 7) — Life }
#   { Implicit Modifier — Resistance }
_AFFIX_HEADER = re.compile(
    r'^\{\s*(?P<side>[A-Za-z ]*?)\s*Modifier(?:\s+"(?P<name>[^"]*)")?(?:\s*\(Tier:\s*(?P<tier>\d+)\))?')


def _parse_body_line(item: Item, line: str) -> None:
    if line.startswith("{") and line.endswith("}"):
        return  # advanced copy affix header: { Prefix Modifier "Hale" (Tier: 7) }
    if line == "Unidentified":
        item.identified = False
        return
    if line == "Corrupted":
        item.corrupted = True
        return
    if line in ("Mirrored", "Split", "Unmodifiable", "Sanctified"):
        return
    if line.startswith("Item Level:"):
        item.ilvl = _to_int(line.split(":", 1)[1])
        return
    if line.startswith("Quality:") or line.startswith("Quality ("):
        item.quality = _to_int(line.split(":", 1)[1]) if ":" in line else None
        return
    if line.startswith("Stack Size:"):
        value = line.split(":", 1)[1].split("/")[0]
        item.stack_size = _to_int(value) or 1
        return
    if line.startswith("Level:") and item.rarity == "Gem":
        item.gem_level = _to_int(line.split(":", 1)[1])
        return
    if line.startswith("Note:"):
        item.note = line.split(":", 1)[1].strip()
        return
    if line.startswith("Requires"):
        item.requirements = line.split(":", 1)[1].strip() if ":" in line else line[len("Requires"):].strip()
        return
    if _PROPERTY.match(line):
        item.properties.append(line)
        return
    if line.endswith(".") or line.startswith('"'):
        return  # descriptive / flavour text, never a modifier
    kind = "explicit"
    m = _KIND_SUFFIX.search(line)
    if m:
        kind = m.group(1).lower()
        line = line[: m.start()]
    rolls = [roll_quality(float(v), float(lo), float(hi)) for v, lo, hi in _VALUE_RANGE.findall(line)]
    rolls = [r for r in rolls if r is not None]
    line = _ROLL_RANGE.sub("", line)
    line = re.sub(r"\s+—\s+Unscalable Value\s*$", "", line).strip()
    if line:
        item.mods.append(Mod(text=line, kind=kind, roll=_mean(rolls)))


# --------------------------------------------------------------------------- trade JSON
# Mod lines may come as plain strings (with tier info in item.extended.mods/hashes)
# or as objects carrying their own affix info; both are handled.
_JSON_MOD_KEYS = {
    "implicitMods": "implicit",
    "explicitMods": "explicit",
    "runeMods": "rune",
    "enchantMods": "enchant",
    "craftedMods": "crafted",
    "fracturedMods": "fractured",
    "desecratedMods": "desecrated",
}


def from_trade_json(data: dict, listing: dict | None = None) -> Item:
    item = Item(source="listed")
    item.rarity = data.get("rarity") or FRAME_TYPES.get(data.get("frameType", -1), "")
    item.name = strip_markup(data.get("name") or "")
    item.type_line = strip_markup(data.get("typeLine") or "")
    item.base_type = strip_markup(data.get("baseType") or item.type_line)
    item.ilvl = data.get("ilvl")
    item.identified = bool(data.get("identified", True))
    item.corrupted = bool(data.get("corrupted", False))
    item.stack_size = int(data.get("stackSize") or 1)
    item.note = data.get("note") or ""
    item.item_id = data.get("id") or ""
    item.icon = data.get("icon") or ""
    item.w, item.h = int(data.get("w") or 1), int(data.get("h") or 1)
    for prop in data.get("properties") or []:
        pname = strip_markup(prop.get("name", ""))
        values = prop.get("values") or []
        first = values[0][0] if values and values[0] else ""
        if pname == "Quality":
            item.quality = _to_int(first)
        elif pname == "Level" and item.rarity == "Gem":
            item.gem_level = _to_int(first)
        text = _format_property(pname, values)
        if text:
            item.properties.append(text)
    reqs = [_format_property(strip_markup(r.get("name", "")), r.get("values") or [])
            for r in data.get("requirements") or []]
    item.requirements = ", ".join(r for r in reqs if r)
    extended = data.get("extended") or {}
    hashes = extended.get("hashes") or {}
    affix_lists = extended.get("mods") or {}
    for key, kind in _JSON_MOD_KEYS.items():
        entries = data.get(key) or []
        if all(isinstance(e, str) for e in entries):
            mods = [Mod(text=strip_markup(e), kind=kind) for e in entries]
            _attach_trade_hashes(mods, hashes.get(kind) or [], affix_lists.get(kind) or [])
        else:
            mods = [m for m in (_mod_from_object(e, kind) for e in entries) if m]
        item.mods.extend(mods)
    if listing:
        stash = listing.get("stash") or {}
        item.stash_name = stash.get("name") or ""
        item.x, item.y = stash.get("x"), stash.get("y")
        item.indexed = listing.get("indexed") or ""
        price = listing.get("price") or {}
        if price.get("amount") is not None:
            item.note = f"{price.get('type', '~price')} {price.get('amount')} {price.get('currency', '')}".strip()
            item.price_amount = float(price["amount"])
            item.price_currency = price.get("currency") or ""
    item.raw = f"{data.get('id', '')}|{item.name}|{item.type_line}|{'|'.join(m.text for m in item.mods)}"
    return item


def _format_property(name: str, values: list) -> str:
    """Trade JSON property -> display text. Names may contain {0} placeholders."""
    vals = [strip_markup(str(v[0])) for v in values if v]
    if "{0}" in name:
        for i, v in enumerate(vals):
            name = name.replace("{%d}" % i, v)
        return name
    if not name:
        return ", ".join(vals)
    return f"{name}: {', '.join(vals)}" if vals else name


def _mod_from_object(entry, kind: str) -> Mod | None:
    """Mod line given as an object, as some PoE2 trade results do:
    {"description": "+87 to maximum Life", "hash": "explicit.stat_...", "mods": [{name, tier, level, magnitudes}]}
    """
    if isinstance(entry, str):
        return Mod(text=strip_markup(entry), kind=kind)
    if not isinstance(entry, dict):
        return None
    text = entry.get("description") or entry.get("text") or ""
    if not isinstance(text, str) or not text:
        return None
    mod = Mod(text=strip_markup(text), kind=kind)
    if isinstance(entry.get("hash"), str):
        mod.stat_id = entry["hash"]
    _apply_affixes(mod, [a for a in entry.get("mods") or [] if isinstance(a, dict)])
    return mod


def affix_level(affix: dict) -> int | None:
    lvl = affix.get("level")
    return int(lvl) if isinstance(lvl, (int, float)) else None


def _apply_affixes(mod: Mod, sources: list[dict]) -> None:
    if not sources:
        return
    # When two affixes feed one line, describe it by the stronger one.
    best = max(sources, key=lambda a: affix_level(a) or 0)
    mod.affix = best.get("name") or ""
    mod.tier = str(best.get("tier") or "")
    mod.level = affix_level(best)
    mod.roll = _roll_from_magnitudes(mod, sources)


def _roll_from_magnitudes(mod: Mod, sources: list[dict]) -> float | None:
    """Roll quality of a trade mod line from its affixes' magnitudes
    ([{"hash": stat id, "min": .., "max": ..}], one per number in the line).
    Several affixes adding to one line: their ranges add up."""
    if not mod.stat_id:
        return None
    lows: list[float] | None = None
    highs: list[float] = []
    for affix in sources:
        mags = [m for m in affix.get("magnitudes") or []
                if isinstance(m, dict) and m.get("hash") == mod.stat_id]
        if not mags:
            continue
        try:
            lo = [float(m["min"]) for m in mags]
            hi = [float(m.get("max", m["min"])) for m in mags]
        except (KeyError, TypeError, ValueError):
            return None
        if lows is None:
            lows, highs = lo, hi
        elif len(lo) == len(lows):
            lows = [a + b for a, b in zip(lows, lo)]
            highs = [a + b for a, b in zip(highs, hi)]
        else:
            return None
    if not lows:
        return None
    values = [float(v) for v in _NUMBER.findall(mod.text)]
    if len(values) != len(lows):
        return None
    rolls = [roll_quality(v, lo, hi) for v, lo, hi in zip(values, lows, highs)]
    rolls = [r for r in rolls if r is not None]
    return _mean(rolls)


def _attach_trade_hashes(mods: list[Mod], hashes: list, affixes: list) -> None:
    """Attach stat ids and affix tier info to the mod lines of one kind.

    Trade data layout: `extended.hashes.explicit[i] = [stat_id, [affix indices]]`
    lines up with `explicitMods[i]`; the indices point into
    `extended.mods.explicit`, the list of affixes ({name, tier, level, magnitudes}).
    One affix can produce several lines (hybrid mods), and several affixes can add
    to one line. If the counts don't line up, nothing is attached rather than risk
    pairing a line with the wrong stat.
    """
    if len(hashes) != len(mods):
        return
    for mod, entry in zip(mods, hashes):
        if not isinstance(entry, list) or not entry:
            continue
        if isinstance(entry[0], str):
            mod.stat_id = entry[0]
        idxs = entry[1] if len(entry) > 1 and isinstance(entry[1], list) else []
        _apply_affixes(mod, [affixes[j] for j in idxs if isinstance(j, int) and 0 <= j < len(affixes)
                             and isinstance(affixes[j], dict)])
