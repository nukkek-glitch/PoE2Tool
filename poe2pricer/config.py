"""Configuration loaded from a TOML file (see config.example.toml)."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


DEFAULT_IGNORED_STATS = (
    "light radius",
    "stun threshold",
    "attribute requirements",
    "thorns",
    "mana regeneration rate",
    "per enemy killed",
)


RATE_SOURCES = ("poe.ninja", "trade")


@dataclass
class Config:
    # Trade league id exactly as the trade site spells it, e.g. "Standard".
    # `poe2pricer diagnose` lists the valid ids.
    league: str = "Standard"
    # Your account name incl. discriminator, e.g. "Exile#1234". Used by the
    # `listed` source and to ignore your own listings when pricing.
    account_name: str = ""
    # Optional. Only set if the trade API refuses anonymous requests.
    # This cookie is your full website login - never share it.
    poesessid: str = ""
    # Put in the User-Agent so GGG can contact the tool's operator if it misbehaves.
    contact: str = ""

    # Which listings count as "the market". "securable" = instant buyout
    # (Merchant tab) listings, which are the most honest prices.
    # Alternatives: "available", "online", "any".
    listing_status: str = "securable"

    # Where currency exchange rates come from: "poe.ninja" (in-game Currency
    # Exchange trades; falls back to the trade site if unavailable) or "trade"
    # (asking prices of trade-site bulk offers only).
    rate_source: str = "poe.ninja"

    # Verdict thresholds, in exalted orbs.
    sell_threshold_ex: float = 10.0
    vendor_threshold_ex: float = 2.0
    # Fewer comparable listings than this lowers confidence (and a SELL becomes CHECK).
    min_listings: int = 3
    # Stat filters use (rolled value * ratio) as the minimum.
    stat_min_ratio: float = 0.85
    # Hard cap on trade searches spent on one item. Searches are the scarce resource:
    # GGG allows about 600 per 6 hours per IP.
    max_searches_per_item: int = 2
    # Modifiers whose text contains any of these are left out of rare/magic searches.
    # They rarely change the price, but requiring them shrinks the pool of comparable
    # items to a few overpriced ones. Edit to taste.
    ignored_stats: list = field(default_factory=lambda: list(DEFAULT_IGNORED_STATS))
    # Rare/magic affixes whose tier requires less than this fraction of the item's
    # level (capped at 82) are treated as low tier and left out of the search.
    # 0.5 on an ilvl 82 item: affixes below level 41 are ignored. 0 = off.
    min_mod_level_ratio: float = 0.5
    # Normal (white) items below this item level are not priced at all.
    price_normal_bases_min_ilvl: int = 82

    # Dump-tab monitoring (needs account_name). Your listed items are checked every
    # this many minutes (0 = off); new ones get priced, gone ones removed.
    listed_poll_minutes: int = 10
    # Only items in stash tabs with these names ([] = every tab with listings).
    listed_stash_names: list = field(default_factory=list)
    # Re-price items automatically once their price is this old (0 = only on request).
    reprice_after_hours: float = 12.0

    # Your shop: listed tabs that aren't dump tabs (e.g. the Merchant tab), shown on
    # the Shop page, with a sales log. [] = every listed tab not in listed_stash_names.
    shop_stash_names: list = field(default_factory=list)
    # Shop warnings: a listing older than this many days turns yellow, and gets
    # redder up to 3x as old. A price this many times the market estimate is flagged.
    stale_listing_days: float = 3.0
    overpriced_ratio: float = 1.5
    # Beep on Windows when a shop item disappears (probably sold).
    sale_sound: bool = True

    web_host: str = "127.0.0.1"
    web_port: int = 8765
    cache_dir: str = ".cache"


def load_config(path: str | Path | None) -> Config:
    cfg = Config()
    if path is None:
        return cfg
    p = Path(path)
    if not p.exists():
        return cfg
    with p.open("rb") as fh:
        data = tomllib.load(fh)
    # Keys from older versions of the config template.
    old_tab = data.pop("listed_stash_name", None)
    if old_tab and "listed_stash_names" not in data:
        data["listed_stash_names"] = [old_tab]
    known = {f.name: f.type for f in fields(Config)}
    unknown = set(data) - set(known)
    if unknown:
        raise ValueError(f"Unknown config keys in {p}: {', '.join(sorted(unknown))}")
    for key, value in data.items():
        current = getattr(cfg, key)
        if isinstance(current, float) and isinstance(value, int):
            value = float(value)
        if key in ("ignored_stats", "listed_stash_names", "shop_stash_names"):
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ValueError(f"Config key {key!r} should be a list of strings")
        elif type(value) is not type(current):
            raise ValueError(f"Config key {key!r} should be {type(current).__name__}, got {type(value).__name__}")
        setattr(cfg, key, value)
    if cfg.rate_source not in RATE_SOURCES:
        raise ValueError(f"Config key 'rate_source' should be one of {', '.join(RATE_SOURCES)}")
    return cfg


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        # JSON string escapes are valid TOML basic-string escapes.
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    raise TypeError(f"cannot write {type(value).__name__} to config")


def update_config_file(path: str | Path, updates: dict) -> None:
    """Change some top-level keys of config.toml in place, keeping comments and layout.

    The result is parsed again before it is written; if it doesn't hold exactly
    the intended values, the file is left untouched and ValueError is raised.
    """
    p = Path(path)
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    lines = text.splitlines()
    for key, value in updates.items():
        new_line = f"{key} = {_toml_value(value)}"
        pat = re.compile(rf"^\s*{re.escape(key)}\s*=")
        idx = next((i for i, line in enumerate(lines) if pat.match(line)), None)
        if idx is None:
            # Top-level keys must come before the first [table] header.
            table = next((i for i, line in enumerate(lines) if line.lstrip().startswith("[")), len(lines))
            lines.insert(table, new_line)
            continue
        end = idx
        rest = lines[idx].split("=", 1)[1].strip()
        if rest.startswith("[") and not _closes(rest):
            # A multi-line array: replace through its closing bracket.
            end = next((j for j in range(idx + 1, len(lines)) if _closes(lines[j])), idx)
        lines[idx:end + 1] = [new_line]
    new_text = "\n".join(lines) + "\n"
    parsed = tomllib.loads(new_text)
    before = tomllib.loads(text) if text else {}
    for key, value in updates.items():
        if parsed.get(key) != value:
            raise ValueError(f"could not update {key!r} in {p}; edit it by hand")
    for key in before:
        if key not in updates and before[key] != parsed.get(key):
            raise ValueError(f"updating {p} would change {key!r}; edit it by hand")
    tmp = p.with_suffix(".tmp")
    tmp.write_text(new_text, encoding="utf-8")
    tmp.replace(p)


def _closes(line: str) -> bool:
    """Does this line end a TOML array (outside strings and comments)?"""
    code = re.sub(r'"(?:[^"\\]|\\.)*"', '""', line).split("#", 1)[0]
    return code.count("]") > code.count("[") or (code.strip().startswith("[") and code.strip().endswith("]"))
