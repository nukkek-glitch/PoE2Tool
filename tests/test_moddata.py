from poe2pricer.item import Item, Mod
from poe2pricer.moddata import ModData, build_index, can_spawn
from poe2pricer.sales import calibrate
from poe2pricer.store import Store


def _mod(name, typ, gen, lvl, text, spawn):
    return {"domain": "item", "generation_type": gen, "required_level": lvl, "name": name, "type": typ,
            "text": text, "spawn_weights": [{"tag": t, "weight": w} for t, w in spawn]}


RAW_MODS = {
    "Fire1": _mod("of the Whelpling", "FireResistance", "suffix", 1, "+(6-10)% to [Resistances|Fire Resistance]",
                  [("ring", 1), ("default", 0)]),
    "Fire2": _mod("of the Salamander", "FireResistance", "suffix", 12, "+(11-15)% to [Resistances|Fire Resistance]",
                  [("ring", 1), ("default", 0)]),
    "Fire3": _mod("of the Drake", "FireResistance", "suffix", 36, "+(26-30)% to [Resistances|Fire Resistance]",
                  [("ring", 1), ("default", 0)]),
    "Fire4": _mod("of the Kiln", "FireResistance", "suffix", 82, "+(41-45)% to [Resistances|Fire Resistance]",
                  [("ring", 1), ("default", 0)]),
    "Boots": _mod("Fleet", "MovementVelocity", "prefix", 1, "(10-14)% increased Movement Speed",
                  [("boots", 1), ("default", 0)]),
    "Monster": dict(_mod("x", "X", "suffix", 1, "+5% to Fire Resistance", []), domain="monster"),
}
RAW_BASES = {"a": {"name": "Sapphire Ring", "domain": "item", "item_class": "Ring", "tags": ["ring", "default"]},
             "b": {"name": "Leather Boots", "domain": "item", "item_class": "Boots", "tags": ["boots", "default"]}}


def _data():
    return ModData("/nonexistent", index=build_index(RAW_MODS, RAW_BASES))


def test_index_keeps_only_rollable_item_affixes():
    idx = build_index(RAW_MODS, RAW_BASES)
    assert {m["id"] for m in idx["mods"]} == {"Fire1", "Fire2", "Fire3", "Fire4", "Boots"}
    fire4 = next(m for m in idx["mods"] if m["id"] == "Fire4")
    assert fire4["lines"] == [("+#% to fire resistance", [(41.0, 45.0)])] and fire4["gen"] == "S"


def test_first_matching_spawn_tag_decides():
    assert can_spawn([["ring", 1], ["default", 0]], {"ring", "default"})
    assert not can_spawn([["ring", 1], ["default", 0]], {"boots", "default"})
    assert not can_spawn([["default", 0], ["ring", 1]], {"ring", "default"})


def test_tier_roll_and_potential_from_plain_text():
    item = Item(rarity="Rare", name="X", type_line="Sapphire Ring", base_type="Sapphire Ring", ilvl=50,
                mods=[Mod("+28% to Fire Resistance", "explicit"), Mod("+44% to Fire Resistance", "implicit")])
    assert _data().annotate(item) == 1  # implicits aren't affixes
    m = item.mods[0]
    # On an ilvl 50 ring, of the Drake (level 36) is the best reachable tier, but ranks
    # second of four overall.
    assert (m.tier, m.level, m.affix, m.tiers) == ("S2", 36, "of the Drake", 4)
    assert abs(m.roll - 0.5) < 1e-9
    assert abs(m.potential - 28 / 30) < 1e-9 and m.best == "30"
    assert item.mods[1].tier == ""


def test_high_item_level_raises_the_bar():
    item = Item(rarity="Rare", name="X", type_line="Sapphire Ring", base_type="Sapphire Ring", ilvl=84,
                mods=[Mod("+28% to Fire Resistance", "explicit")])
    _data().annotate(item)
    assert item.mods[0].best == "45" and abs(item.mods[0].potential - 28 / 45) < 1e-9


def test_affixes_that_cannot_roll_on_the_base_are_skipped():
    item = Item(rarity="Rare", name="X", type_line="Sapphire Ring", base_type="Sapphire Ring", ilvl=80,
                mods=[Mod("12% increased Movement Speed", "explicit")])
    assert _data().annotate(item) == 0 and item.mods[0].tier == ""
    boots = Item(rarity="Rare", name="X", type_line="Leather Boots", base_type="Leather Boots", ilvl=80,
                 mods=[Mod("14% increased Movement Speed", "explicit")])
    assert _data().annotate(boots) == 1
    assert boots.mods[0].tier == "P1" and boots.mods[0].roll == 1.0


def test_existing_tier_from_the_game_is_kept():
    item = Item(rarity="Rare", name="X", type_line="Sapphire Ring", base_type="Sapphire Ring", ilvl=80,
                mods=[Mod("+28% to Fire Resistance", "explicit", tier="S3", roll=0.4)])
    _data().annotate(item)
    assert item.mods[0].tier == "S3" and item.mods[0].roll == 0.4 and item.mods[0].potential is not None


def test_not_loaded_annotates_nothing():
    item = Item(rarity="Rare", name="X", type_line="Sapphire Ring", mods=[Mod("+28% to Fire Resistance", "explicit")])
    assert ModData("/nonexistent").annotate(item) == 0


def test_store_update_items(tmp_path):
    store = Store(tmp_path / "items.json")
    store.add(Item(rarity="Rare", name="X", type_line="Sapphire Ring", base_type="Sapphire Ring", ilvl=50,
                   mods=[Mod("+28% to Fire Resistance", "explicit")]))
    data = _data()
    assert store.update_items(lambda it: data.annotate(it) > 0) == 1
    assert Store(tmp_path / "items.json").snapshot()[0]["mods"][0]["tier"] == "S2"


def _sale(price, market, days):
    return {"final_price": {"ex": price}, "market_ex": market, "days_listed": days}


def test_calibration_needs_enough_sales():
    cal = calibrate([_sale(8, 10, 1)] * 4, [])
    assert cal["n"] == 4 and cal["ratio"] is None


def test_calibration_ratio_and_sell_through():
    sales = [_sale(8, 10, 1), _sale(9, 10, 2), _sale(10, 10, 3), _sale(17, 20, 0.5), _sale(16, 20, 1)]
    open_listings = [(30, 20, 6.0), (25, 20, 4.0), (10, 10, 2.0)]
    cal = calibrate(sales, open_listings)
    assert cal["n"] == 5 and abs(cal["ratio"] - 0.85) < 1e-9
    by = {b["label"]: b for b in cal["buckets"]}
    assert (by["below market"]["sold"], by["below market"]["unsold"]) == (3, 0)
    assert (by["at market"]["sold"], by["at market"]["unsold"]) == (2, 1)
    assert (by["above market"]["sold"], by["above market"]["unsold"]) == (0, 2)
    assert by["above market"]["sell_through"] == 0 and by["above market"]["median_days_unsold"] == 5.0


def test_base_found_from_magic_name_or_item_class():
    magic = Item(rarity="Magic", name="", type_line="Sapphire Ring of the Drake", ilvl=80,
                 mods=[Mod("+28% to Fire Resistance", "explicit")])
    assert _data().annotate(magic) == 1
    odd = Item(rarity="Rare", name="X", type_line="Unknown Band", base_type="Unknown Band", item_class="Rings",
               ilvl=80, mods=[Mod("+28% to Fire Resistance", "explicit")])
    assert _data().annotate(odd) == 1


def test_unknown_base_is_not_guessed():
    item = Item(rarity="Rare", name="X", type_line="Mystery Thing", base_type="Mystery Thing", ilvl=80,
                mods=[Mod("+28% to Fire Resistance", "explicit")])
    assert _data().annotate(item) == 0 and item.mods[0].tier == ""
