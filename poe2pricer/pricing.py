"""Turn an Item into a price estimate using the trade site.

Strategy per item type (cheapest first, because search requests are the bottleneck):

* stackables / currency / waystones etc. that appear in the exchange catalogue
  -> bulk exchange endpoint, priced per unit and multiplied by stack size
* uniques -> search by name + base
* rares / magic -> search by base type + the item's stat rolls (min = roll * stat_min_ratio),
  folding resistances and life into pseudo totals and leaving out filler stats
  (config `ignored_stats`). If nothing at all matches, require one stat fewer.
* normal items -> base type + item level, only above price_normal_bases_min_ilvl

All prices are normalised to exalted orbs.
"""

from __future__ import annotations

import logging
import statistics
import time
from dataclasses import dataclass, field
from typing import Any

from .config import Config
from .item import Item, strip_markup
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
    priced_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}

    @classmethod
    def from_dict(cls, d: dict) -> "PriceResult":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)


def estimate(prices: list[float], instant: bool) -> tuple[float, float, int] | None:
    """(typical, low, count) from asking prices (in exalted).

    Instant-buyout listings can really be bought at that price, so the cheapest
    ones are the market: to sell, you have to compete with them. The estimate is
    the median of the cheapest three.

    Whisper (in-person) listings are different: the cheapest are often bait or
    AFK sellers. Prices under half the median of the cheapest ten are dropped
    first, then the median of the cheapest five is used.
    """
    p = sorted(x for x in prices if x and x > 0)
    if not p:
        return None
    if instant:
        return statistics.median(p[:3]), p[0], len(p)
    ref = statistics.median(p[:10])
    kept = [x for x in p if x >= ref * 0.5] or p
    return statistics.median(kept[:5]), kept[0], len(p)


def robust_ratio(ratios: list[float]) -> float:
    """Typical exchange ratio from sorted offers, ignoring a cluster of bait offers at the bottom."""
    head = sorted(ratios)[:20]
    ref = statistics.median(head)
    kept = [r for r in head if r >= ref * 0.6] or head
    return statistics.median(kept[:7])


class Pricer:
    def __init__(self, api: TradeAPI, cfg: Config):
        self.api = api
        self.cfg = cfg
        self._stats: StatCatalog | None = None
        self._static: dict[str, str] | None = None     # normalized name -> exchange id
        self._bases: list[str] | None = None
        self._rates: dict[str, tuple[float | None, float]] = {}
        self._cache: dict[str, tuple[float, PriceResult]] = {}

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
            self._static = {}
            for group in self.api.static().get("result", []):
                for e in group.get("entries", []):
                    if e.get("id") and e.get("text"):
                        self._static.setdefault(normalize(e["text"]), e["id"])
        return self._static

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
        try:
            ratios, _ = self.exchange_ratios(currency)
            value = robust_ratio(ratios) if ratios else None
        except TradeAPIError as exc:
            log.warning("could not get exchange rate for %s: %s", currency, exc)
            value = None
        # Cache failures too, so one odd currency doesn't cost a request per listing.
        self._rates[currency] = (value, time.time())
        return value

    def cached_rate(self, currency: str) -> float | None:
        """Rate if already known; never makes a request."""
        cached = self._rates.get(currency)
        return cached[0] if cached else None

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

    def _price(self, item: Item) -> PriceResult:
        self.resolve_base(item)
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

    def _stat_filters(self, item: Item) -> tuple[list[dict], list[str], list[str], int]:
        """(filters, unmatched mod texts, ignored mod texts, number of mods considered)."""
        cat = self.stats
        filters: list[dict] = []
        unmatched: list[str] = []
        ignored: list[str] = []
        ratio = self.cfg.stat_min_ratio

        res, life, folded = pseudo_totals(item)
        res_pseudo = cat.total_resistance_pseudo()
        life_pseudo = cat.total_life_pseudo()
        use_res = res > 0 and res_pseudo is not None
        use_life = life > 0 and life_pseudo is not None
        if use_res:
            filters.append({"id": res_pseudo.id, "value": {"min": int(res * ratio)}})
        if use_life:
            filters.append({"id": life_pseudo.id, "value": {"min": int(life * ratio)}})

        considered = 0
        for mod in item.mods_of("explicit", "fractured", "desecrated", "crafted"):
            norm = normalize(mod.text)
            if id(mod) in folded:
                is_res = "resistance" in norm
                if (is_res and use_res) or (not is_res and use_life):
                    considered += 1
                    continue
            if self._is_ignored(norm):
                ignored.append(mod.text)
                continue
            considered += 1
            match = cat.match(mod, prefer_local=item.has_local_mods)
            if match is None:
                unmatched.append(mod.text)
                continue
            f: dict[str, Any] = {"id": match.stat_id}
            if match.value is not None:
                v = match.value * ratio if match.value > 0 else match.value / ratio
                f["value"] = {"min": round(v, 2) if abs(v) < 10 else int(v)}
            if not any(x["id"] == f["id"] for x in filters):
                filters.append(f)
        return filters, unmatched, ignored, considered

    def _price_by_stats(self, item: Item) -> PriceResult:
        filters, unmatched, ignored, considered = self._stat_filters(item)
        if not filters:
            return PriceResult(status="no_data", method="stats",
                               notes=["no modifiers could be matched to trade stats"] +
                                     [f"unmatched: {t}" for t in unmatched])
        rarity = "rare" if item.rarity == "Rare" else "magic"
        n = len(filters)
        floor = min(n, 2)
        attempts = list(range(n, floor - 1, -1))[: max(1, self.cfg.max_searches_per_item)]
        best: PriceResult | None = None
        searches = 0
        for required in attempts:
            q = self._base_query(item, rarity)
            group = {"type": "and", "filters": filters} if required == n else \
                    {"type": "count", "value": {"min": required}, "filters": filters}
            q["stats"] = [group]
            res = self._search_and_estimate(item, q, method="stats")
            searches += res.searches_used
            if required < n:
                res.notes.append(f"relaxed: comparables match {required} of {n} stat filters")
                res.confidence = "low"
            best = res
            # Only relax when nothing comparable exists: relaxed matches lack some of
            # this item's stats and would drag the estimate down.
            if res.listings > 0 or res.status == "error":
                break
        assert best is not None
        best.searches_used = searches
        if ignored:
            best.notes.append("left out as filler: " + "; ".join(ignored))
        if unmatched:
            best.notes.extend(f"not used in search: {t}" for t in unmatched)
            if considered and len(unmatched) / considered > 0.3:
                best.confidence = "low"
        if best.status == "no_data":
            best.notes.insert(0, "no comparable listings - usually means low value, but unusual combos also land here")
        return best

    # ---------------------------------------------------------------- search
    def _search_and_estimate(self, item: Item, query: dict, method: str) -> PriceResult:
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
        # 20 listings: enough to see the price floor, and only two fetch requests.
        fetched = self.api.fetch(ids[:20], sid)
        own = self.cfg.account_name.strip().lower()
        prices, comparables, seen_accounts = [], [], set()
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
            p = self.listing_price_ex(listing)
            if p is None:
                continue
            prices.append(p)
            price = listing.get("price") or {}
            comparables.append({"amount": price.get("amount"), "currency": price.get("currency"),
                                "ex": round(p, 2), "account": acct, "indexed": listing.get("indexed", "")})
        comparables.sort(key=lambda c: c["ex"])
        est = estimate(prices, self.instant)
        if est is None:
            res = PriceResult(status="no_data", method=method, trade_url=url, total_matches=total,
                              searches_used=1, notes=["matches found but none had a usable price"])
        else:
            typical, low, count = est
            conf = "high" if count >= 2 * self.cfg.min_listings else \
                   "medium" if count >= self.cfg.min_listings else "low"
            res = PriceResult(status="ok", method=method, unit_ex=typical, value_ex=typical * item.stack_size,
                              low_ex=low * item.stack_size, listings=count, total_matches=total,
                              confidence=conf, trade_url=url, searches_used=1, comparables=comparables[:10])
        self._cache[cache_key] = (time.time(), res)
        return res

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
