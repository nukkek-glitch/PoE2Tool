from poe2pricer.item import Item, Mod
from poe2pricer.stats import StatCatalog, normalize, pseudo_totals

from .conftest import STATS

cat = StatCatalog(STATS)


def test_normalize():
    assert normalize("+87 to maximum Life") == "# to maximum life"
    assert normalize("+# to maximum Life") == "# to maximum life"
    assert normalize("Adds 5 to 10.5 Physical Damage") == "adds # to # physical damage"


def test_option_stats_skipped():
    assert cat.get("explicit.allocates") is None


def test_simple_match():
    m = cat.match(Mod("+87 to maximum Life"), prefer_local=False)
    assert m.stat_id == "explicit.life" and m.value == 87


def test_implicit_and_fractured_groups():
    assert cat.match(Mod("+20% to Cold Resistance", "implicit"), False).stat_id == "implicit.cold_res"
    assert cat.match(Mod("+50 to maximum Life", "fractured"), False).stat_id == "fractured.life"


def test_local_preference():
    assert cat.match(Mod("62% increased Armour"), prefer_local=True).stat_id == "explicit.armour_local"
    assert cat.match(Mod("62% increased Armour"), prefer_local=False).stat_id == "explicit.armour_global"


def test_two_value_stat_is_averaged():
    m = cat.match(Mod("Adds 10 to 20 Physical Damage"), prefer_local=True)
    assert m.stat_id == "explicit.phys_local" and m.value == 15


def test_reduced_is_negated_increased():
    m = cat.match(Mod("10% reduced Mana Cost of Skills"), prefer_local=False)
    assert m.stat_id == "explicit.mana_cost" and m.value == -10


def test_unknown_mod():
    assert cat.match(Mod("Something entirely new"), False) is None


def test_known_stat_id_wins():
    m = cat.match(Mod("whatever text 5", stat_id="explicit.dex"), False)
    assert m.stat_id == "explicit.dex"


def test_pseudo_lookup_and_totals():
    assert cat.total_resistance_pseudo().id == "pseudo.pseudo_total_elemental_resistance"
    assert cat.total_life_pseudo().id == "pseudo.pseudo_total_life"
    # text lookup alone must not land on the "count of resistance mods" decoy
    assert cat.find_pseudo("+#% total Elemental Resistance").id == "pseudo.pseudo_total_elemental_resistance"
    assert cat.find_pseudo("# total Elemental Resistances").id == "pseudo.pseudo_count_elemental_resistances"
    item = Item(mods=[Mod("+20% to Cold Resistance", "implicit"), Mod("+38% to Fire Resistance"),
                      Mod("+10% to all Elemental Resistances"), Mod("+12% to Fire and Lightning Resistances"),
                      Mod("+87 to maximum Life"), Mod("+21 to Dexterity")])
    res, life, folded = pseudo_totals(item)
    assert res == 20 + 38 + 30 + 24
    assert life == 87
    assert len(folded) == 5
