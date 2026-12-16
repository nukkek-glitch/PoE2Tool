"""Turn an Item into a price estimate using the trade site.

Strategy per item type (cheapest first, because search requests are the bottleneck):

* stackables / currency / waystones etc. that appear in the exchange catalogue
  -> poe.ninja (in-game Currency Exchange data) if it has them, else the trade
  site's bulk exchange offers; priced per unit and multiplied by stack size
* uniques -> search by name + base
* rares / magic -> search by base type + the item's stat rolls (min = roll * stat_min_ratio),
  folding resistances and life into pseudo totals and leaving out filler stats
  (config `ignored_stats`) and low-tier affixes (config `min_mod_level_ratio`).
  If nothing at all matches, drop the weakest affix and search again.
* normal items -> base type + item level, only above price_normal_bases_min_ilvl

All prices are normalised to exalted orbs. Currency rates come from poe.ninja,
falling back to trade-site bulk offers (config `rate_source`).
"""

from __future__ import annotations

import json
import logging
import math
import re
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import Config
from .item import Item, from_trade_json, strip_markup
from .ninja import Ninja
from .stats import StatCatalog, normalize, pseudo_totals
from .tradeapi import TradeAPI, TradeAPIError

log = logging.getLogger(__name__)

BASE_CURRENCY = "exalted"
RATE_TTL = 30 * 60
PRICE_CACHE_TTL = 20 * 60


@dataclass
class PriceResult:
    status: str                 # ok | no_data | skipped | error
    method: str = ""            # exchange | unique | stats | base
    value_ex: float | None = None   # whole stack
    unit_ex: float | None = None
    low_ex: float | None = None
    listings: int = 0
    total_matches: int = 0
    confidence: str = ""        # high | medium | low
    verdict: str = ""           # SELL | MAYBE | VENDOR | CHECK
    notes: list[str] = field(default_factory=list)
    trade_url: str = ""
    searches_used: int = 0
    # The listings the estimate was based on, so you can see *why*:
    # [{"amount": 2, "currency": "exalted", "ex": 2.0, "account": "x#1", "indexed": "..."}]
    comparables: list[dict] = field(default_factory=list)
    # Modifiers not used in the search, and why ("filler", "low tier ...", ...)
    left_out: dict[str, str] = field(default_factory=dict)
    # Middle half of the comparable asking prices (whole stack), and how many were culled.
    range_low_ex: float | None = None
    range_high_ex: float | None = None
    culled: int = 0
    # Median price of the (up to) five comparables most like the item.
    closest_ex: float | None = None
    priced_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}

    @classmethod
    def from_dict(cls, d: dict) -> "PriceResult":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)


HIGH_CULL = 4.0        # asking more than this many times the typical price: not a comparable
AGE_HALF_DAYS = 5.0    # a listing this many days old counts half as much as a fresh one
FETCH_LISTINGS = 30    # listings looked at per search (3 fetch requests)


@dataclass
class Estimate:
    typical: float
    low: float          # cheapest kept listing
    count: int          # listings used
    p25: float          # middle half of the kept asking prices
    p75: float
    lo_cut: float       # prices outside [lo_cut, hi_cut] were culled
    hi_cut: float
    n_eff: float = 0.0  # effective number of listings once weights are applied

    @property
    def spread(self) -> float:
        return self.p75 / self.p25 if self.p25 > 0 else float("inf")


def _quantile(sorted_vals: list[float], q: float) -> float:
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    i = int(pos)
    j = min(i + 1, len(sorted_vals) - 1)
    return sorted_vals[i] + (sorted_vals[j] - sorted_vals[i]) * (pos - i)


def weighted_median(pairs: list[tuple[float, float]]) -> float:
    """Median of (value, weight) pairs sorted by value; equal weights give the plain median."""
    total = sum(w for _, w in pairs)
    acc = 0.0
    for i, (x, w) in enumerate(pairs):
        acc += w
        if abs(acc - total / 2) < 1e-9 and i + 1 < len(pairs):
            return (x + pairs[i + 1][0]) / 2
        if acc > total / 2:
            return x
    return pairs[-1][0]


def estimate(prices: list[float], instant: bool, weights: list[float] | None = None) -> Estimate | None:
    """Typical selling price from comparable asking prices (in exalted).

    1. Cull outliers around the lower median (with two prices: the cheaper one).
       Above HIGH_CULL x (10x with only two prices): placeholder prices
       ("~price 999 divine" dump tabs) and wishful thinking. From four listings
       up, also below 1/4 (instant buyout) or 1/2 (whisper): mistakes and bait;
       whisper listings get the stricter cut because the cheapest are often AFK.
    2. The estimate is the (weighted) median of the cheapest half of what's left,
       using at least 3 listings: what you'd have to price at to sell in
       reasonable time. Asking prices run above what items actually sell for, so
       the full median would be too optimistic. Weights favour listings that are
       most like the item and recently listed (see Pricer._search_and_estimate).
    """
    w = weights or [1.0] * len(prices)
    pairs = sorted((x, max(1e-6, wi)) for x, wi in zip(prices, w) if x and x > 0)
    if not pairs:
        return None
    p = [x for x, _ in pairs]
    n = len(p)
    ref = p[(n - 1) // 2]
    # With very few listings there's no telling which one is odd: only cull the extreme.
    hi_cut = ref * (HIGH_CULL if n >= 3 else 10 * HIGH_CULL / 4)
    lo_cut = ref * (0.25 if instant else 0.5) if n >= 4 else 0.0
    kept = [(x, wi) for x, wi in pairs if lo_cut <= x <= hi_cut] or pairs
    k = min(len(kept), max(3, math.ceil(len(kept) / 2)))
    values = [x for x, _ in kept]
    ws = [wi for _, wi in kept]
    return Estimate(typical=weighted_median(kept[:k]), low=values[0], count=len(kept),
                    p25=_quantile(values, 0.25), p75=_quantile(values, 0.75), lo_cut=lo_cut, hi_cut=hi_cut,
                    n_eff=sum(ws) ** 2 / sum(x * x for x in ws))


def confidence_of(est: Estimate, min_listings: int) -> str:
    """More listings and a tighter price range = more confidence."""
    n = est.n_eff or est.count
    if n >= 2 * min_listings and est.spread <= 2.5:
        return "high"
    if n >= min_listings - 0.5 and est.spread <= 4:
        return "medium"
    return "low"


def suggest_listing(r: "PriceResult | None", divine_ex: float | None) -> dict | None:
    """A listing price that should sell: at the cheapest comparable, but not below 85 % of
    the estimate (the cheapest can be a mistake). Rounded down to a price people type:
    whole exalted, or divine with one decimal from 1 divine up.

    Returns {"amount", "currency", "ex", "note"} or None if there's no estimate.
    """
    if r is None or r.status != "ok" or not r.value_ex:
        return None
    value = r.value_ex
    target = value
    if r.method not in ("poe.ninja", "exchange") and r.low_ex:
        target = min(value, max(r.low_ex, 0.85 * value))
    if divine_ex and target >= divine_ex:
        amount, currency = max(1.0, math.floor(target / divine_ex * 10) / 10), "divine"
        ex = amount * divine_ex
    elif target >= 1:
        amount, currency = float(math.floor(target)), "exalted"
        ex = amount
    else:
        amount, currency = max(0.1, math.floor(target * 10) / 10), "exalted"
        ex = amount
    text = f"{amount:g}"
    return {"amount": amount, "currency": currency, "ex": ex, "note": f"~price {text} {currency}"}


def _best_number(best: str) -> float | None:
    """'199' or '12 to 24' (best value text from the mod table) -> its average."""
    vals = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", best or "")]
    return sum(vals) / len(vals) if vals else None


def _parse_iso(iso: str) -> float | None:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if iso else None
    except ValueError:
        return None


def fmt_ex(v: float) -> str:
    return f"{v:.0f}" if v >= 10 else f"{v:.1f}"


def robust_ratio(ratios: list[float]) -> float:
    """Typical exchange ratio from sorted offers, ignoring a cluster of bait offers at the bottom."""
    head = sorted(ratios)[:20]
    ref = statistics.median(head)
    kept = [r for r in head if r >= ref * 0.6] or head
    return statistics.median(kept[:7])


class Pricer:
    def __init__(self, api: TradeAPI, cfg: Config, ninja: Ninja | None = None, moddata=None):
        self.api = api
        self.cfg = cfg
        self.moddata = moddata  # ModData (tiers and ranges from the game's mod table), optional
        if ninja is None and cfg.rate_source == "poe.ninja":
            ninja = Ninja(lambda: cfg.league, cfg.cache_dir)
        self.ninja = ninja
        self.rate_sources: dict[str, str] = {}  # currency -> where its rate came from
        self._currency_ids: set[str] | None = None
        self._stats: StatCatalog | None = None
        self._static: dict[str, str] | None = None     # normalized name -> exchange id
        self._bases: list[str] | None = None
        self._rates: dict[str, tuple[float | None, float]] = {}
        self._cache: dict[str, tuple[float, PriceResult]] = {}
        # Affix name -> required level, learned from every listing fetched. Lets
        # clipboard items (whose text has tiers but no levels) use the low-tier rule.
        self._levels_path = Path(cfg.cache_dir) / "affix-levels.json"
        self.mod_levels: dict[str, int] = self._load_levels()

    def _load_levels(self) -> dict[str, int]:
        try:
            return {k: int(v) for k, v in json.loads(self._levels_path.read_text(encoding="utf-8")).items()}
        except (OSError, ValueError, AttributeError):
            return {}

    def learn_affix_levels(self, items: list[dict]) -> None:
        before = len(self.mod_levels)
        for it in items:
            it = it or {}
            groups = list(((it.get("extended") or {}).get("mods") or {}).values())
            # Mod lines given as objects carry their affixes inline.
            for key in ("explicitMods", "implicitMods", "fracturedMods", "desecratedMods", "craftedMods"):
                groups.extend(e.get("mods") for e in it.get(key) or [] if isinstance(e, dict))
            for affixes in groups:
                for a in affixes or []:
                    if isinstance(a, dict) and a.get("name") and isinstance(a.get("level"), (int, float)):
                        self.mod_levels[a["name"]] = int(a["level"])
        if len(self.mod_levels) != before:
            try:
                self._levels_path.parent.mkdir(parents=True, exist_ok=True)
                self._levels_path.write_text(json.dumps(self.mod_levels), encoding="utf-8")
            except OSError:
                log.warning("could not save %s", self._levels_path)

    @property
    def instant(self) -> bool:
        return self.cfg.listing_status == "securable"

    # --------------------------------------------------------------- catalogs
    @property
    def stats(self) -> StatCatalog:
        if self._stats is None:
            self._stats = StatCatalog(self.api.stats())
        return self._stats

    @property
    def static(self) -> dict[str, str]:
        if self._static is None:
            self._static, self._static_names = {}, {}
            for group in self.api.static().get("result", []):
                for e in group.get("entries", []):
                    if e.get("id") and e.get("text"):
                        self._static.setdefault(normalize(e["text"]), e["id"])
                        self._static_names.setdefault(e["id"], e["text"])
        return self._static

    def currency_name(self, currency_id: str) -> str:
        try:
            self.static
        except TradeAPIError:
            return currency_id
        return self._static_names.get(currency_id, currency_id)

    @property
    def bases(self) -> list[str]:
        if self._bases is None:
            names = set()
            for group in self.api.items().get("result", []):
                for e in group.get("entries", []):
                    if not e.get("name") and e.get("type"):
                        names.add(strip_markup(e["type"]))
            self._bases = sorted(names, key=len, reverse=True)
        return self._bases

    def resolve_base(self, item: Item) -> None:
        if item.base_type:
            return
        if item.rarity == "Magic":
            for base in self.bases:
                if base in item.type_line:
                    item.base_type = base
                    return
        item.base_type = item.type_line

    # ------------------------------------------------------------- currency
    def exchange_ratios(self, want: str) -> tuple[list[float], str]:
        """Sorted exalted-per-unit ratios of current bulk offers for `want`, and the search id."""
        data = self.api.exchange(have=[BASE_CURRENCY], want=[want])
        ratios = []
        for entry in (data.get("result") or {}).values():
            for offer in ((entry or {}).get("listing") or {}).get("offers") or []:
                pay, get = offer.get("exchange") or {}, offer.get("item") or {}
                if pay.get("currency") != BASE_CURRENCY or not get.get("amount") or not pay.get("amount"):
                    continue
                if get.get("stock") is not None and get["stock"] < get["amount"]:
                    continue
                ratios.append(pay["amount"] / get["amount"])
        return sorted(ratios), data.get("id", "")

    def rate(self, currency: str) -> float | None:
        """Value of one unit of `currency` in exalted orbs."""
        if currency == BASE_CURRENCY:
            return 1.0
        cached = self._rates.get(currency)
        if cached and time.time() - cached[1] < RATE_TTL:
            return cached[0]
        value = None
        if self.ninja:
            hit = self.ninja.currency(currency, self.currency_name(currency))
            if hit:
                value, self.rate_sources[currency] = hit.ex, "poe.ninja"
        if value is None:
            try:
                ratios, _ = self.exchange_ratios(currency)
                value = robust_ratio(ratios) if ratios else None
                self.rate_sources[currency] = "trade bulk offers"
            except TradeAPIError as exc:
                log.warning("could not get exchange rate for %s: %s", currency, exc)
        # Cache failures too, so one odd currency doesn't cost a request per listing.
        self._rates[currency] = (value, time.time())
        return value

    def rates_changed(self, r: PriceResult, tolerance: float = 0.5) -> bool:
        """Was any comparable converted at a rate more than `tolerance` off today's?

        Loose on purpose: normal market drift shouldn't cost searches, but a
        conversion that was wildly wrong (chaos at 200 ex instead of 7) should.
        """
        if r.method in ("exchange", "poe.ninja"):
            return False
        for c in r.comparables or []:
            amount, cur, ex = c.get("amount"), c.get("currency"), c.get("ex")
            if not amount or not cur or ex is None or cur == BASE_CURRENCY:
                continue
            try:
                now = self.rate(cur)
            except TradeAPIError:
                continue
            if now and abs(ex / amount / now - 1) > tolerance:
                return True
        return False

    def reset_rates(self) -> None:
        """Forget rates and cached searches (after a league switch)."""
        self._rates.clear()
        self._cache.clear()
        self.rate_sources.clear()
        if self.ninja:
            self.ninja.clear()

    def cached_rate(self, currency: str) -> float | None:
        """Rate if already known; never makes a request."""
        cached = self._rates.get(currency)
        return cached[0] if cached else None

    @property
    def currency_ids(self) -> set[str]:
        """Ids in the trade site's "Currency" group: the only things a real price is quoted in."""
        if self._currency_ids is None:
            ids = set()
            for group in self.api.static().get("result", []):
                if str(group.get("id", "")).lower() == "currency":
                    ids.update(e["id"] for e in group.get("entries", []) if e.get("id"))
            self._currency_ids = ids
        return self._currency_ids

    def listing_price_ex(self, listing: dict) -> float | None:
        price = (listing or {}).get("price") or {}
        amount, cur = price.get("amount"), price.get("currency")
        if not amount or not cur:
            return None
        r = self.rate(cur)
        return amount * r if r is not None else None

    # ------------------------------------------------------------------ main
    def price(self, item: Item) -> PriceResult:
        try:
            result = self._price(item)
        except TradeAPIError as exc:
            log.warning("pricing %s failed: %s", item.display_name, exc)
            if exc.body:
                log.debug("response body: %s", exc.body)
            result = PriceResult(status="error", notes=[str(exc)])
        self._apply_verdict(item, result)
        return result

    def annotate(self, item: Item) -> None:
        """Resolve the base type and place every modifier in the game's tier table."""
        self.resolve_base(item)
        if self.moddata:
            self.moddata.annotate(item)

    def _price(self, item: Item) -> PriceResult:
        self.annotate(item)
        if not item.identified and item.rarity in ("Rare", "Magic"):
            return PriceResult(status="skipped", notes=["unidentified - identify it to price the mods"])

        static_id = self.static.get(normalize(item.type_line)) or self.static.get(normalize(item.base_type))
        if static_id and (item.rarity not in ("Unique", "Rare", "Magic") or "waystone" in item.item_class.lower()):
            return self._price_exchange(item, static_id)
        if item.rarity == "Unique":
            return self._price_unique(item)
        if item.rarity in ("Rare", "Magic"):
            return self._price_by_stats(item)
        if item.rarity == "Normal":
            if (item.ilvl or 0) < self.cfg.price_normal_bases_min_ilvl:
                return PriceResult(status="skipped",
                                   notes=[f"normal item below ilvl {self.cfg.price_normal_bases_min_ilvl}"])
            return self._price_base(item, with_ilvl=True)
        return self._price_base(item, with_ilvl=False)

    # ------------------------------------------------------------ strategies
    def _price_exchange(self, item: Item, static_id: str) -> PriceResult:
        if self.ninja:
            hit = self.ninja.find(item.type_line) or self.ninja.find(item.base_type)
            if hit:
                change = f", {hit.change_7d:+.0f}% in 7 days" if hit.change_7d is not None else ""
                return PriceResult(status="ok", method="poe.ninja", unit_ex=hit.ex,
                                   value_ex=hit.ex * item.stack_size, low_ex=None,
                                   confidence=hit.confidence, searches_used=0,
                                   notes=[f"poe.ninja (in-game Currency Exchange trades): "
                                          f"{hit.ex:.3g} ex each, traded volume {hit.volume_div:.3g}{change}"])
        return self._price_trade_exchange(item, static_id)

    def _price_trade_exchange(self, item: Item, static_id: str) -> PriceResult:
        ratios, sid = self.exchange_ratios(static_id)
        if not ratios:
            return PriceResult(status="no_data", method="exchange",
                               notes=["no bulk exchange offers for exalted orbs"], searches_used=1)
        per = robust_ratio(ratios)
        offers = len(ratios)
        return PriceResult(status="ok", method="exchange", unit_ex=per, value_ex=per * item.stack_size,
                           low_ex=ratios[0] * item.stack_size, listings=offers, total_matches=offers,
                           confidence="high" if offers >= 5 else "medium" if offers >= 2 else "low",
                           trade_url=self.api.exchange_url(sid) if sid else "", searches_used=1,
                           comparables=[{"amount": round(r, 3), "currency": "exalted", "ex": r}
                                        for r in ratios[:10]])

    def _base_query(self, item: Item, rarity: str | None) -> dict:
        # The trade website always sends a (possibly empty) stats group; do the same.
        q: dict[str, Any] = {"status": {"option": self.cfg.listing_status}, "type": item.base_type,
                             "stats": [{"type": "and", "filters": []}], "filters": {}}
        if rarity:
            q["filters"]["type_filters"] = {"filters": {"rarity": {"option": rarity}}}
        q["filters"]["misc_filters"] = {"filters": {"corrupted": {"option": "true" if item.corrupted else "false"}}}
        return q

    def _price_unique(self, item: Item) -> PriceResult:
        q = self._base_query(item, "unique")
        q["name"] = item.name
        res = self._search_and_estimate(item, q, method="unique")
        res.notes.append("unique priced by name only - check rolls manually if it looks valuable")
        return res

    def _price_base(self, item: Item, with_ilvl: bool) -> PriceResult:
        q = self._base_query(item, "normal" if item.rarity == "Normal" else None)
        if with_ilvl and item.ilvl:
            q["filters"].setdefault("type_filters", {"filters": {}})["filters"]["ilvl"] = {"min": item.ilvl}
        res = self._search_and_estimate(item, q, method="base")
        if item.rarity == "Gem":
            res.notes.append("gem level and quality were not part of the search")
        return res

    def _is_ignored(self, norm_text: str) -> bool:
        return any(w.lower() in norm_text for w in self.cfg.ignored_stats)

    def low_tier_cutoff(self, item: Item) -> float | None:
        """Affix level below which a mod counts as low tier for this item (None = feature off).

        Tier *numbers* are not used: sources disagree on whether PoE2 counts them up
        or down. The level an affix tier requires is unambiguous: higher = better.
        """
        ratio = self.cfg.min_mod_level_ratio
        if ratio <= 0:
            return None
        return ratio * min(item.ilvl or 82, 82)

    def _stat_filters(self, item: Item) -> tuple[list[dict], dict[str, str], int]:
        """Build stat filters for a rare/magic item.

        Returns (filters, {mod text: why it was left out}, number of mods considered).
        Each filter carries a private "_level" (affix level, if known) used to decide
        which filter to drop first when nothing matches; it's stripped before sending.
        """
        cat = self.stats
        filters: list[dict] = []
        left_out: dict[str, str] = {}
        ratio = self.cfg.stat_min_ratio
        cutoff = self.low_tier_cutoff(item)
        for mod in item.mods:
            if mod.level is None and mod.affix in self.mod_levels:
                mod.level = self.mod_levels[mod.affix]

        # Resistances and life are summed into pseudo totals whatever their tier:
        # several mediocre resistances still make a sellable ring.
        res, life, folded = pseudo_totals(item)
        res_pseudo = cat.total_resistance_pseudo()
        life_pseudo = cat.total_life_pseudo()
        use_res = res > 0 and res_pseudo is not None
        use_life = life > 0 and life_pseudo is not None
        if use_res:
            filters.append({"id": res_pseudo.id, "value": {"min": int(res * ratio)}, "_level": None,
                            "_value": res, "_scale": res, "_pseudo": "res"})
        if use_life:
            filters.append({"id": life_pseudo.id, "value": {"min": int(life * ratio)}, "_level": None,
                            "_value": life, "_scale": life, "_pseudo": "life"})

        considered = 0
        for mod in item.mods_of("explicit", "fractured", "desecrated", "crafted"):
            norm = normalize(mod.text)
            if id(mod) in folded:
                is_res = "resistance" in norm
                if (is_res and use_res) or (not is_res and use_life):
                    considered += 1
                    continue
            if self._is_ignored(norm):
                left_out[mod.text] = "filler"
                continue
            if cutoff is not None and mod.level is not None and mod.level < cutoff:
                left_out[mod.text] = f"low tier (affix level {mod.level} < {cutoff:.0f})"
                continue
            considered += 1
            match = cat.match(mod, prefer_local=item.has_local_mods)
            if match is None:
                left_out[mod.text] = "no matching trade stat"
                continue
            f: dict[str, Any] = {"id": match.stat_id, "_level": mod.level, "_text": mod.text,
                                 "_potential": mod.potential, "_value": match.value,
                                 "_scale": _best_number(mod.best) or (abs(match.value) if match.value else None)}
            if match.value is not None:
                v = match.value * ratio if match.value > 0 else match.value / ratio
                f["value"] = {"min": round(v, 2) if abs(v) < 10 else int(v)}
            if not any(x["id"] == f["id"] for x in filters):
                filters.append(f)
        return filters, left_out, considered

    def _price_by_stats(self, item: Item) -> PriceResult:
        filters, left_out, considered = self._stat_filters(item)
        if not filters:
            low = [t for t, why in left_out.items() if why.startswith("low tier")]
            note = ("every modifier is low tier or filler - most likely vendor trash" if low
                    else "no modifiers could be matched to trade stats")
            return PriceResult(status="no_data", method="stats", notes=[note], left_out=left_out)
        rarity = "rare" if item.rarity == "Rare" else "magic"
        best: PriceResult | None = None
        searches = 0
        active = list(filters)
        dropped: list[str] = []
        count_min: int | None = None
        for attempt in range(max(1, self.cfg.max_searches_per_item)):
            q = self._base_query(item, rarity)
            clean = [{k: v for k, v in f.items() if not k.startswith("_")} for f in active]
            q["stats"] = [{"type": "and", "filters": clean} if count_min is None else
                          {"type": "count", "value": {"min": count_min}, "filters": clean}]
            res = self._search_and_estimate(item, q, method="stats", targets=active)
            searches += res.searches_used
            best = res
            # Only relax when nothing comparable exists: relaxed matches lack some of
            # this item's stats and would drag the estimate down.
            if res.listings > 0 or res.status == "error" or len(active) <= 1:
                break
            ranked = [f for f in active if f.get("_potential") is not None]
            leveled = [f for f in active if f.get("_level") is not None]
            if ranked or leveled:
                # Drop the weakest affix: it's the least likely to be what buyers pay for.
                # "Weakest" = furthest from the best value possible here, else lowest tier.
                weakest = (min(ranked, key=lambda f: f["_potential"]) if ranked
                           else min(leveled, key=lambda f: f["_level"]))
                active.remove(weakest)
                dropped.append(weakest.get("_text", weakest["id"]))
            elif len(active) > 2:
                count_min = len(active) - 1 - attempt
                if count_min < 2:
                    break
            else:
                break
        assert best is not None
        best.searches_used = searches
        best.left_out = left_out
        if dropped:
            best.notes.append("relaxed: also matched items without " + "; ".join(dropped))
            best.confidence = "low"
        if count_min is not None:
            best.notes.append(f"relaxed: comparables match {count_min} of {len(active)} stat filters")
            best.confidence = "low"
        for text, why in left_out.items():
            best.notes.append(f"left out ({why}): {text}")
        unmatched = [t for t, why in left_out.items() if why == "no matching trade stat"]
        if considered and len(unmatched) / considered > 0.3:
            best.confidence = "low"
        if best.status == "no_data":
            best.notes.insert(0, "no comparable listings - usually means low value, but unusual combos also land here")
        return best

    # ---------------------------------------------------------------- search
    def _search_and_estimate(self, item: Item, query: dict, method: str,
                             targets: list[dict] | None = None) -> PriceResult:
        body = {"query": query, "sort": {"price": "asc"}}
        cache_key = repr(body)
        hit = self._cache.get(cache_key)
        if hit and time.time() - hit[0] < PRICE_CACHE_TTL:
            cached = hit[1]
            per = cached.unit_ex
            return PriceResult(**{**cached.to_dict(), "notes": list(cached.notes), "searches_used": 0,
                                  "value_ex": per * item.stack_size if per is not None else None,
                                  "low_ex": (cached.low_ex / max(1, cached_stack(cached)) * item.stack_size)
                                  if cached.low_ex is not None else None})
        log.debug("search %s", body)
        try:
            data = self.api.search(body)
        except TradeAPIError:
            log.warning("query rejected: %s", body)
            raise
        sid, ids, total = data.get("id", ""), data.get("result") or [], data.get("total", 0)
        url = self.api.search_url(sid) if sid else ""
        if not ids:
            res = PriceResult(status="no_data", method=method, trade_url=url, searches_used=1)
            self._cache[cache_key] = (time.time(), res)
            return res
        fetched = self.api.fetch(ids[:FETCH_LISTINGS], sid)
        self.learn_affix_levels([r.get("item") for r in fetched])
        own = self.cfg.account_name.strip().lower()
        currencies = self.currency_ids
        prices, weights, comparables, seen_accounts, odd = [], [], [], set(), 0
        now = time.time()
        for r in fetched:
            listing = r.get("listing") or {}
            acct = (listing.get("account") or {}).get("name") or ""
            if own and acct.lower() == own:
                continue
            if r.get("id") and r.get("id") == item.item_id:
                continue  # the very item being priced
            if acct.lower() in seen_accounts:
                continue  # one seller with ten copies should count once
            seen_accounts.add(acct.lower())
            price = listing.get("price") or {}
            if currencies and price.get("currency") and price["currency"] not in currencies:
                odd += 1    # "5645 waystone-11": a placeholder, not a price
                continue
            p = self.listing_price_ex(listing)
            if p is None:
                continue
            sim = self.similarity(targets, r.get("item") or {}) if targets else 1.0
            indexed = _parse_iso(listing.get("indexed") or "")
            days = max(0.0, (now - indexed) / 86400) if indexed else None
            # A listing that has sat for days at its price isn't selling at that price.
            fresh = 1 / (1 + days / AGE_HALF_DAYS) if days is not None else 1.0
            prices.append(p)
            weights.append(sim * fresh)
            comparables.append({"amount": price.get("amount"), "currency": price.get("currency"),
                                "ex": round(p, 2), "account": acct, "indexed": listing.get("indexed", ""),
                                "sim": round(sim, 2), "age_days": round(days, 1) if days is not None else None,
                                "weight": round(sim * fresh, 2)})
        comparables.sort(key=lambda c: c["ex"])
        est = estimate(prices, self.instant, weights)
        if est is None:
            res = PriceResult(status="no_data", method=method, trade_url=url, total_matches=total,
                              searches_used=1, notes=["matches found but none had a usable price"])
        else:
            culled = 0
            for c in comparables:
                if c["ex"] > est.hi_cut:
                    c["culled"] = f"more than {HIGH_CULL:g}x the typical asking price"
                elif c["ex"] < est.lo_cut and est.count < len(comparables):
                    c["culled"] = "far below the rest - mistake or bait"
                culled += "culled" in c
            n = item.stack_size
            res = PriceResult(status="ok", method=method, unit_ex=est.typical, value_ex=est.typical * n,
                              low_ex=est.low * n, listings=est.count, total_matches=total,
                              confidence=confidence_of(est, self.cfg.min_listings), trade_url=url,
                              searches_used=1, comparables=comparables,
                              range_low_ex=est.p25 * n, range_high_ex=est.p75 * n, culled=culled)
            if targets:
                # Only listings that are actually alike (sim >= 0.75) count as close matches.
                close = sorted((c for c in comparables if "culled" not in c and c["sim"] >= 0.75),
                               key=lambda c: -c["sim"])[:5]
                if len(close) >= 2:
                    res.closest_ex = statistics.median(c["ex"] for c in close) * n
            if culled:
                res.notes.append(f"{culled} listing(s) left out as outliers")
            if est.spread > 4:
                res.notes.append(f"asking prices vary a lot ({fmt_ex(est.p25)}-{fmt_ex(est.p75)} ex for the middle half)")
        if odd:
            res.notes.append(f"{odd} listing(s) priced in non-currency items (e.g. waystones) ignored")
        self._cache[cache_key] = (time.time(), res)
        return res

    def similarity(self, targets: list[dict], comp_json: dict) -> float:
        """How much a comparable listing is like the item, 0..1.

        Per searched stat: the difference between its value and ours, relative to
        the best value that stat can have on this base (so 5 life and 5 % crit
        count in proportion). A comparable carrying extra good modifiers that
        ours lacks is a better item; each one counts as a difference too.
        """
        comp = from_trade_json(comp_json)
        if not comp.mods:
            return 1.0
        if self.moddata:
            comp.base_type = comp.base_type or comp.type_line
            self.moddata.annotate(comp)
        cat = self.stats
        res, life, folded = pseudo_totals(comp)
        values: dict[str, float] = {"__res": res, "__life": life}
        extra = 0.0
        target_ids = {f["id"] for f in targets}
        for mod in comp.mods:
            m = cat.match(mod, prefer_local=comp.has_local_mods)
            if m is not None and m.value is not None:
                values[m.stat_id] = values.get(m.stat_id, 0.0) + m.value
            if mod.kind not in ("explicit", "fractured", "desecrated", "crafted") or id(mod) in folded:
                continue
            if (m is not None and m.stat_id in target_ids) or self._is_ignored(normalize(mod.text)):
                continue
            extra += (1.0 if mod.potential >= 0.7 else 0.0) if mod.potential is not None else 0.5
        diffs = []
        for f in targets:
            v, scale = f.get("_value"), f.get("_scale")
            if v is None or not scale:
                continue
            c = values.get("__" + f["_pseudo"]) if f.get("_pseudo") else values.get(f["id"])
            if c is not None:
                diffs.append(min(1.0, abs(abs(c) - abs(v)) / abs(scale)))
        d = (sum(diffs) / len(diffs) if diffs else 0.0) + 0.15 * extra
        return 1 / (1 + 3 * d)

    # --------------------------------------------------------------- verdict
    def _apply_verdict(self, item: Item, r: PriceResult) -> None:
        if r.status == "error":
            r.verdict = "CHECK"
        elif r.status == "skipped":
            r.verdict = "CHECK" if not item.identified else "VENDOR"
        elif r.status == "no_data":
            r.verdict = "VENDOR"
        elif r.value_ex is not None and r.value_ex >= self.cfg.sell_threshold_ex:
            r.verdict = "SELL" if r.confidence != "low" else "CHECK"
        elif r.value_ex is not None and r.value_ex >= self.cfg.vendor_threshold_ex:
            r.verdict = "MAYBE"
        else:
            r.verdict = "VENDOR"

    def divine_rate(self) -> float | None:
        try:
            return self.rate("divine")
        except TradeAPIError:
            return None


def cached_stack(r: PriceResult) -> int:
    if r.unit_ex and r.value_ex:
        return max(1, round(r.value_ex / r.unit_ex))
    return 1
