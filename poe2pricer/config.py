"""Configuration loaded from a TOML file (see config.example.toml)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, fields
from pathlib import Path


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

    # Verdict thresholds, in exalted orbs.
    sell_threshold_ex: float = 10.0
    vendor_threshold_ex: float = 2.0
    # Fewer comparable listings than this lowers confidence (and a SELL becomes CHECK).
    min_listings: int = 3
    # Stat filters use (rolled value * ratio) as the minimum.
    stat_min_ratio: float = 0.85
    # Hard cap on trade searches spent on one item (search requests are the scarce resource).
    max_searches_per_item: int = 3
    # Normal (white) items below this item level are not priced at all.
    price_normal_bases_min_ilvl: int = 82

    # `listed` source: only price items in a stash tab with this name ("" = all tabs).
    listed_stash_name: str = ""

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
    known = {f.name: f.type for f in fields(Config)}
    unknown = set(data) - set(known)
    if unknown:
        raise ValueError(f"Unknown config keys in {p}: {', '.join(sorted(unknown))}")
    for key, value in data.items():
        current = getattr(cfg, key)
        if isinstance(current, float) and isinstance(value, int):
            value = float(value)
        if type(value) is not type(current):
            raise ValueError(f"Config key {key!r} should be {type(current).__name__}, got {type(value).__name__}")
        setattr(cfg, key, value)
    return cfg
