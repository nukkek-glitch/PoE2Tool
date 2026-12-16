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


def test_estimate_uses_cheapest_half_not_just_three():
    prices = [1, 20, 21, 22, 25, 30, 40, 42, 45, 50]
    est = estimate(prices, instant=True)
    # 1 is under a quarter of the lower median (25) and culled; 9 left, median of cheapest 5
    assert est.count == 9 and est.low == 20 and est.typical == 22
    assert est.p25 == 22 and est.p75 == 42


def test_estimate_culls_placeholder_prices():
    # The Lazuli Ring case: 2 ex, 10 ex and a "5645 waystone" dump-tab price (79030 ex)
    est = estimate([2, 10, 79030], instant=False)
    assert est.count == 2 and est.typical == 6  # median of 2 and 10, not of 10 and 79030
    est = estimate([10, 79030], instant=True)
    assert est.typical == 10


def test_estimate_whisper_listings_drop_bait():
    est = estimate([1, 20, 21, 22, 25, 30, 40], instant=False)
    assert est.low == 20 and est.count == 6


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
    # own listing excluded; 1 divine = 151 ex (median of 150, 152) is 6x the rest: culled
    assert res.listings == 2 and res.value_ex == 22.5 and res.low_ex == 20 and res.culled == 1
    assert [(c["amount"], c["currency"], c["account"], "culled" in c) for c in res.comparables] == [
        (20, "exalted", "a", False), (25, "exalted", "c", False), (1, "divine", "b", True)]
    assert res.status == "ok" and res.verdict == "CHECK"  # only 2 listings: low confidence
    assert res.trade_url == "https://trade/s1"


def test_rare_relaxes_only_when_nothing_found(api, cfg):
    cfg.max_searches_per_item = 3  # no affix levels known: falls back to "n-1 of n" count groups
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
    api.search_responses = [{"id": "s1", "result": ["a"], "total": 1}]
    api.fetch_responses["s1"] = [listing(2, account="z")]
    res = Pricer(api, cfg).price(parse_clipboard(SCEPTRE))
    ids = [f["id"] for f in api.searches[0]["query"]["stats"][0]["filters"]]
    assert all("mana" not in i for i in ids)
    assert res.left_out == {"33% increased Mana Regeneration Rate": "filler"}
    assert any("left out (filler): 33% increased Mana Regeneration Rate" in n for n in res.notes)


def test_item_itself_not_its_own_comparable(api, cfg):
    item = parse_clipboard(UNIQUE)
    item.item_id = "mine"
    api.search_responses = [{"id": "u", "result": ["mine", "b"], "total": 2}]
    api.fetch_responses["u"] = [dict(listing(1, account="someone"), id="mine"), dict(listing(7, account="x"), id="b")]
    res = Pricer(api, cfg).price(item)
    assert res.listings == 1 and res.value_ex == 7


ADVANCED_RING = """Item Class: Rings
Rarity: Rare
Storm Loop
Sapphire Ring
--------
Item Level: 82
--------
{ Implicit Modifier — Elemental, Cold, Resistance }
+20(20-30)% to Cold Resistance (implicit)
--------
{ Prefix Modifier "Hale" (Tier: 7) — Life }
+30(25-34) to maximum Life
{ Suffix Modifier "of the Fox" (Tier: 2) — Attribute }
+28(25-28) to Dexterity
{ Suffix Modifier "of Speed" (Tier: 3) — Speed }
12% increased Movement Speed
"""


def test_advanced_copy_tiers_parsed():
    item = parse_clipboard(ADVANCED_RING)
    tiers = {m.text: (m.affix, m.tier) for m in item.mods}
    assert tiers["+30 to maximum Life"] == ("Hale", "P7")
    assert tiers["+28 to Dexterity"] == ("of the Fox", "S2")
    assert tiers["+20% to Cold Resistance"] == ("", "")


def test_low_tier_affixes_left_out_using_learned_levels(api, cfg):
    pricer = Pricer(api, cfg)
    # levels learned earlier from fetched listings; "of Speed" is weak at level 10
    pricer.learn_affix_levels([{"extended": {"mods": {"explicit": [
        {"name": "of the Fox", "tier": "S2", "level": 60}, {"name": "of Speed", "tier": "S3", "level": 10}]}}}])
    api.search_responses = [{"id": "s1", "result": ["a"], "total": 1}]
    api.fetch_responses["s1"] = [listing(3, account="z")]
    res = pricer.price(parse_clipboard(ADVANCED_RING))
    ids = [f["id"] for f in api.searches[0]["query"]["stats"][0]["filters"]]
    assert "explicit.ms" not in ids and "explicit.dex" in ids
    assert res.left_out["12% increased Movement Speed"].startswith("low tier (affix level 10 < 41)")
    # learned levels persist for the next run
    assert Pricer(api, cfg).mod_levels["of Speed"] == 10
    # private bookkeeping keys never reach the trade site
    assert all(not k.startswith("_") for f in api.searches[0]["query"]["stats"][0]["filters"] for k in f)


def test_all_low_tier_means_no_search(api, cfg):
    item = parse_clipboard(SCEPTRE)
    for m in item.mods:
        m.level = 1
    item.ilvl = 80
    res = Pricer(api, cfg).price(item)
    assert api.searches == [] and res.verdict == "VENDOR"
    assert "low tier" in res.notes[0]


def test_relaxation_drops_weakest_affix_first(api, cfg):
    cfg.min_mod_level_ratio = 0  # keep every affix in the first search
    item = parse_clipboard(ADVANCED_BOOTS)
    levels = {"+120 to maximum Life": 70, "62% increased Armour": 15, "30% increased Movement Speed": 55}
    for m in item.mods:
        m.level = levels[m.text]
    api.search_responses = [{"id": "s1", "result": [], "total": 0}, {"id": "s2", "result": ["a"], "total": 1}]
    api.fetch_responses["s2"] = [listing(9, account="z")]
    res = Pricer(api, cfg).price(item)
    second = [f["id"] for f in api.searches[1]["query"]["stats"][0]["filters"]]
    assert api.searches[1]["query"]["stats"][0]["type"] == "and"
    assert "explicit.armour_local" not in second and "explicit.ms" in second
    assert any("without 62% increased Armour" in n for n in res.notes) and res.confidence == "low"


def test_affix_levels_learned_from_inline_mod_objects(api, cfg):
    pricer = Pricer(api, cfg)
    pricer.learn_affix_levels([{"explicitMods": [
        {"description": "+87 to maximum Life", "mods": [{"name": "Hale", "tier": "P4", "level": 44}]},
        "plain text line"]}])
    assert pricer.mod_levels == {"Hale": 44}


def test_diagnose_sample_description(api, cfg, capsys, tmp_path):
    from poe2pricer.__main__ import describe_trade_sample
    api.fetch_responses["s"] = [{"id": "a", "item": {"explicitMods": [
        {"description": "+87 to maximum Life", "hash": "explicit.life", "mods": [{"name": "Hale", "tier": "P4", "level": 44}]}]}}]
    describe_trade_sample(api, {"id": "s", "result": ["a"]}, cfg)
    out = capsys.readouterr().out
    assert "explicitMods are dict" in out and "P4/lvl 44: +87 to maximum Life" in out
    assert "low-tier filtering is active" in out
    assert (tmp_path / "cache" / "trade-sample.json").exists()


def test_suggested_listing_price():
    from poe2pricer.pricing import PriceResult, suggest_listing
    # Cheapest comparable 11, estimate 13.4: list at the cheapest, rounded down.
    s = suggest_listing(PriceResult(status="ok", method="stats", value_ex=13.4, low_ex=11.6), 190)
    assert (s["amount"], s["currency"], s["note"]) == (11, "exalted", "~price 11 exalted")
    # A suspiciously cheap lowest listing doesn't drag it below 85 % of the estimate.
    s = suggest_listing(PriceResult(status="ok", method="stats", value_ex=100, low_ex=20), 190)
    assert s["amount"] == 85
    # From one divine up: divine with one decimal.
    s = suggest_listing(PriceResult(status="ok", method="stats", value_ex=400, low_ex=380), 190)
    assert (s["amount"], s["currency"], s["note"]) == (2.0, "divine", "~price 2 divine")
    assert suggest_listing(PriceResult(status="no_data"), 190) is None


def test_prices_in_non_currency_items_are_ignored(api, cfg):
    api.search_responses = [{"id": "s1", "result": ["i1", "i2", "i3"], "total": 3}]
    api.fetch_responses["s1"] = [listing(2, account="a"), listing(10, account="b"),
                                 listing(5645, "waystone-15", account="c")]
    res = Pricer(api, cfg).price(parse_clipboard(RARE_RING))
    assert res.listings == 2 and res.value_ex == 6
    assert any("non-currency" in n for n in res.notes)
    assert api.exchange_calls == []  # no attempt to find a waystone exchange rate


def _ring_listing(amount, life, dex, extra=None, days=None, account="x"):
    from datetime import datetime, timedelta, timezone
    mods = [f"+{life} to maximum Life", f"+{dex} to Dexterity", "+38% to Fire Resistance",
            "+12% to Lightning Resistance"] + (extra or [])
    indexed = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat() if days is not None else ""
    return {"listing": {"price": {"type": "~price", "amount": amount, "currency": "exalted"},
                        "account": {"name": account}, "indexed": indexed},
            "item": {"frameType": 2, "name": "C", "typeLine": "Sapphire Ring", "baseType": "Sapphire Ring",
                     "ilvl": 80, "implicitMods": ["+20% to Cold Resistance"], "explicitMods": mods}}


def test_similar_and_fresh_listings_count_most(api, cfg):
    api.search_responses = [{"id": "s1", "result": [f"i{i}" for i in range(5)], "total": 5}]
    api.fetch_responses["s1"] = [
        _ring_listing(20, 87, 21, days=40, account="old"),         # same item, unsold for 40 days
        _ring_listing(30, 88, 21, days=0.2, account="twin"),       # same item, fresh
        _ring_listing(32, 90, 22, days=1, account="twin2"),
        _ring_listing(60, 160, 40, days=0.5, account="better"),    # much better rolls
        _ring_listing(65, 87, 21, ["+30% increased Movement Speed"], days=0.5, account="extra"),
    ]
    res = Pricer(api, cfg).price(parse_clipboard(RARE_RING))
    by = {c["account"]: c for c in res.comparables}
    assert by["twin"]["sim"] > 0.95 and by["better"]["sim"] < 0.5 and by["extra"]["sim"] < 0.9
    assert by["old"]["weight"] < 0.2 < by["twin"]["weight"]
    # Unweighted this would be the median of 20, 30, 32 = 30; the stale 20 ex barely counts.
    assert res.value_ex == 30 or res.value_ex == 31
    # Close matches (sim >= 0.75) leave out the much better ring: median of 20, 30, 32, 65.
    assert res.closest_ex == 31


def test_weighted_median_matches_plain_median_with_equal_weights():
    from poe2pricer.pricing import weighted_median
    assert weighted_median([(2, 1), (10, 1)]) == 6
    assert weighted_median([(1, 1), (2, 1), (3, 1)]) == 2
    assert weighted_median([(1, 0.1), (2, 1), (3, 5)]) == 3
