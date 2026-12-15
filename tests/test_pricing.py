from poe2pricer.item import parse_clipboard
from poe2pricer.pricing import Pricer, estimate

from .conftest import listing, offer
from .test_item import ADVANCED_BOOTS, CURRENCY, RARE_RING, UNID

UNIQUE = """Item Class: Rings
Rarity: Unique
Ming's Heart
Amethyst Ring
--------
Item Level: 70
--------
+30% to Chaos Resistance (implicit)
--------
Some unique mod
"""

MAGIC = """Item Class: Rings
Rarity: Magic
Vigorous Sapphire Ring of the Fox
--------
Item Level: 50
--------
+30 to maximum Life
+10 to Dexterity
"""

WAYSTONE = """Item Class: Waystones
Rarity: Rare
Grim Path
Waystone (Tier 15)
--------
Waystone Tier: 15
--------
Item Level: 79
--------
Monsters deal 20% extra Damage as Fire
"""


def test_estimate_drops_bait_listings():
    typical, low, n = estimate([1, 20, 21, 22, 25, 30, 40])
    # 1 is far below the median of the cheapest five (21) and is ignored
    assert low == 20 and typical == 22 and n == 7


def test_estimate_empty():
    assert estimate([]) is None


def _divine_rate(api, rate=150):
    api.exchange_responses["divine"] = {"id": "d", "result": {"a": offer(rate, 1), "b": offer(rate + 2, 1)}}


def test_currency_uses_exchange_and_stack(api, cfg):
    api.exchange_responses["exalted"] = {"id": "x", "result": {}}  # never used: exalted is the base unit
    item = parse_clipboard(CURRENCY.replace("Exalted Orb", "Regal Orb"))
    api.exchange_responses["regal"] = {"id": "r1", "result": {
        "a": offer(1, 4), "b": offer(1, 5), "c": offer(3, 10), "d": offer(1, 2, stock=1)}}
    res = Pricer(api, cfg).price(item)
    assert res.method == "exchange" and res.status == "ok"
    # ratios 0.2, 0.25, 0.3 (the offer with too little stock is ignored) -> median 0.25
    assert abs(res.unit_ex - 0.25) < 1e-9
    assert abs(res.value_ex - 0.25 * 1234) < 1e-6
    assert res.verdict == "SELL"
    assert api.searches == []


def test_rare_query_uses_pseudo_and_converts_currency(api, cfg):
    _divine_rate(api, 150)
    api.search_responses = [{"id": "s1", "result": ["i1", "i2", "i3", "i4"], "total": 4}]
    api.fetch_responses["s1"] = [listing(20, account="a"), listing(1, "divine", account="b"),
                                 listing(25, account="c"), listing(26, account="Me#0001")]
    res = Pricer(api, cfg).price(parse_clipboard(RARE_RING))
    q = api.searches[0]["query"]
    assert q["type"] == "Sapphire Ring"
    assert q["filters"]["type_filters"]["filters"]["rarity"]["option"] == "rare"
    assert q["filters"]["misc_filters"]["filters"]["corrupted"]["option"] == "true"
    group = q["stats"][0]
    assert group["type"] == "and"
    ids = {f["id"]: f.get("value", {}).get("min") for f in group["filters"]}
    # implicit 20 cold + 38 fire + 12 lightning = 70 -> min 59; life 87 -> 73
    assert ids == {"pseudo.pseudo_total_elemental_resistance": 59, "pseudo.pseudo_total_life": 73,
                   "explicit.dex": 17}
    # own listing excluded; 1 divine = 150 ex
    assert res.listings == 3 and res.value_ex == 25 and res.low_ex == 20
    assert res.status == "ok" and res.verdict == "SELL"
    assert res.trade_url == "https://trade/s1"


def test_rare_relaxes_only_when_nothing_found(api, cfg):
    cfg.max_searches_per_item = 3
    api.search_responses = [
        {"id": "s1", "result": [], "total": 0},
        {"id": "s2", "result": ["i1"], "total": 1},
    ]
    api.fetch_responses["s2"] = [listing(3, account="a")]
    res = Pricer(api, cfg).price(parse_clipboard(ADVANCED_BOOTS))
    assert len(api.searches) == 2
    second = api.searches[1]["query"]["stats"][0]
    assert second["type"] == "count" and second["value"]["min"] == 2
    ids = [f["id"] for f in second["filters"]]
    assert "explicit.armour_local" in ids and "explicit.ms" in ids
    assert res.confidence == "low" and res.searches_used == 2
    assert any("relaxed" in n for n in res.notes)
    assert res.verdict == "MAYBE"


def test_rare_with_no_comparables_is_vendor(api, cfg):
    res = Pricer(api, cfg).price(parse_clipboard(RARE_RING))
    assert res.status == "no_data" and res.verdict == "VENDOR"
    assert len(api.searches) == 2  # 3 filters -> all 3, then 2 of 3 (never fewer than 2)


def test_unique_by_name(api, cfg):
    api.search_responses = [{"id": "u", "result": ["a"], "total": 1}]
    api.fetch_responses["u"] = [listing(5, account="x")]
    res = Pricer(api, cfg).price(parse_clipboard(UNIQUE))
    q = api.searches[0]["query"]
    assert q["name"] == "Ming's Heart" and q["type"] == "Amethyst Ring"
    assert "stats" not in q
    assert res.method == "unique" and res.value_ex == 5


def test_magic_base_resolved_from_catalogue(api, cfg):
    Pricer(api, cfg).price(parse_clipboard(MAGIC))
    q = api.searches[0]["query"]
    assert q["type"] == "Sapphire Ring"
    assert q["filters"]["type_filters"]["filters"]["rarity"]["option"] == "magic"


def test_unidentified_skipped(api, cfg):
    res = Pricer(api, cfg).price(parse_clipboard(UNID))
    assert res.status == "skipped" and res.verdict == "CHECK" and api.searches == []


def test_rare_waystone_goes_to_exchange(api, cfg):
    api.exchange_responses["waystone-15"] = {"id": "w", "result": {"a": offer(2, 1)}}
    res = Pricer(api, cfg).price(parse_clipboard(WAYSTONE))
    assert res.method == "exchange" and res.value_ex == 2


def test_low_normal_item_skipped(api, cfg):
    text = "Item Class: Rings\nRarity: Normal\nSapphire Ring\n--------\nItem Level: 40\n"
    res = Pricer(api, cfg).price(parse_clipboard(text))
    assert res.status == "skipped" and res.verdict == "VENDOR"


def test_search_results_are_cached(api, cfg):
    api.search_responses = [{"id": "u", "result": ["a"], "total": 1}]
    api.fetch_responses["u"] = [listing(5, account="x")]
    pricer = Pricer(api, cfg)
    pricer.price(parse_clipboard(UNIQUE))
    again = pricer.price(parse_clipboard(UNIQUE))
    assert len(api.searches) == 1 and again.value_ex == 5 and again.searches_used == 0


def test_api_error_becomes_check(api, cfg):
    from poe2pricer.tradeapi import TradeAPIError

    def boom(body):
        raise TradeAPIError("trade site error 400: bad", status=400)
    api.search = boom
    res = Pricer(api, cfg).price(parse_clipboard(UNIQUE))
    assert res.status == "error" and res.verdict == "CHECK"
