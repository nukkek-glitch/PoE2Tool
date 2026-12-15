from poe2pricer.item import parse_clipboard
from poe2pricer.pricing import Pricer, estimate, robust_ratio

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


def test_estimate_instant_buyout_trusts_cheapest():
    # Instant-buyout listings can really be bought, so the cheap ones are the market.
    typical, low, n = estimate([1, 20, 21, 22, 25, 30, 40], instant=True)
    assert low == 1 and typical == 20 and n == 7


def test_estimate_whisper_listings_drop_bait():
    typical, low, n = estimate([1, 20, 21, 22, 25, 30, 40], instant=False)
    # 1 is far below the median of the cheapest ten (22) and is ignored
    assert low == 20 and typical == 22 and n == 7


def test_estimate_empty():
    assert estimate([], instant=True) is None


def test_robust_ratio_ignores_bait_cluster():
    # three bait offers at 50, the real market around 185-190
    ratios = [50, 50, 52, 180, 185, 186, 188, 188, 190, 191, 195, 200]
    assert 185 <= robust_ratio(ratios) <= 191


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
    assert [c["ex"] for c in res.comparables] == [0.2, 0.25, 0.3]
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
    # own listing excluded; 1 divine = 151 ex (median of 150, 152); instant buyout: median of cheapest 3
    assert res.listings == 3 and res.value_ex == 25 and res.low_ex == 20
    assert [(c["amount"], c["currency"], c["account"]) for c in res.comparables] == [
        (20, "exalted", "a"), (25, "exalted", "c"), (1, "divine", "b")]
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
    assert q["stats"] == [{"type": "and", "filters": []}]  # the trade site expects this even when empty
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


SCEPTRE = """Item Class: Sceptres
Rarity: Rare
Loath Blow
Rattling Sceptre
--------
Spirit: 143 (augmented)
--------
Item Level: 34
--------
Allies in your Presence deal 4 to 11 added Attack Physical Damage
43% increased Spirit
33% increased Mana Regeneration Rate
"""


def test_filler_stats_left_out(api, cfg):
    from poe2pricer.stats import StatCatalog
    api.search_responses = [{"id": "s1", "result": ["a"], "total": 1}]
    api.fetch_responses["s1"] = [listing(2, account="z")]
    res = Pricer(api, cfg).price(parse_clipboard(SCEPTRE))
    ids = [f["id"] for f in api.searches[0]["query"]["stats"][0]["filters"]]
    assert all("mana" not in i for i in ids)
    assert any("left out as filler: 33% increased Mana Regeneration Rate" in n for n in res.notes)


def test_item_itself_not_its_own_comparable(api, cfg):
    item = parse_clipboard(UNIQUE)
    item.item_id = "mine"
    api.search_responses = [{"id": "u", "result": ["mine", "b"], "total": 2}]
    api.fetch_responses["u"] = [dict(listing(1, account="someone"), id="mine"), dict(listing(7, account="x"), id="b")]
    res = Pricer(api, cfg).price(item)
    assert res.listings == 1 and res.value_ex == 7
