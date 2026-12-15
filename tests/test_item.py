from poe2pricer.item import from_trade_json, parse_clipboard, strip_markup

RARE_RING = """Item Class: Rings
Rarity: Rare
Rapture Loop
Sapphire Ring
--------
Requires: Level 52
--------
Item Level: 79
--------
+20% to Cold Resistance (implicit)
--------
+87 to maximum Life
+38% to Fire Resistance
+12% to Lightning Resistance
+21 to Dexterity
--------
Corrupted
"""

ADVANCED_BOOTS = """Item Class: Boots
Rarity: Rare
Doom Stride
Plated Greaves
--------
Quality: +20% (augmented)
Armour: 210 (augmented)
--------
Requires: Level 65, 120 Str
--------
Item Level: 81
--------
{ Prefix Modifier "Hale" (Tier: 3) — Life }
+120(110-124) to maximum Life
{ Prefix Modifier "Fortified" (Tier: 2) — Defences }
62(56-67)% increased Armour
{ Suffix Modifier "of the Cheetah" (Tier: 1) — Speed }
30(30-30)% increased Movement Speed
"""

CURRENCY = """Item Class: Stackable Currency
Rarity: Currency
Exalted Orb
--------
Stack Size: 1,234/5,000
--------
Augments a Rare item with a new random modifier
--------
Right click this item then left click a rare item to apply it.
"""

UNID = """Item Class: Rings
Rarity: Rare
Sapphire Ring
--------
Item Level: 80
--------
+20% to Cold Resistance (implicit)
--------
Unidentified
"""


def test_parse_rare_ring():
    item = parse_clipboard(RARE_RING)
    assert item.item_class == "Rings" and item.rarity == "Rare"
    assert item.name == "Rapture Loop" and item.base_type == "Sapphire Ring"
    assert item.ilvl == 79 and item.corrupted
    assert [(m.kind, m.text) for m in item.mods] == [
        ("implicit", "+20% to Cold Resistance"),
        ("explicit", "+87 to maximum Life"),
        ("explicit", "+38% to Fire Resistance"),
        ("explicit", "+12% to Lightning Resistance"),
        ("explicit", "+21 to Dexterity"),
    ]
    assert not item.has_local_mods


def test_parse_advanced_copy_strips_ranges_and_headers():
    item = parse_clipboard(ADVANCED_BOOTS)
    assert item.quality == 20 and item.ilvl == 81
    assert [m.text for m in item.mods] == [
        "+120 to maximum Life", "62% increased Armour", "30% increased Movement Speed"]
    assert item.has_local_mods


def test_parse_currency_stack_with_thousands_separator():
    item = parse_clipboard(CURRENCY)
    assert item.rarity == "Currency" and item.type_line == "Exalted Orb"
    assert item.stack_size == 1234
    assert item.display_name == "1234 x Exalted Orb"


def test_parse_unidentified():
    item = parse_clipboard(UNID)
    assert not item.identified and item.type_line == "Sapphire Ring" and item.name == ""


def test_windows_line_endings_and_non_items():
    assert parse_clipboard(RARE_RING.replace("\n", "\r\n")).name == "Rapture Loop"
    assert parse_clipboard("hello world") is None


def test_strip_markup():
    assert strip_markup("+15% to [Resistances|Fire Resistance]") == "+15% to Fire Resistance"
    assert strip_markup("+40 to maximum [Life]") == "+40 to maximum Life"


def test_from_trade_json_with_hashes():
    data = {
        "id": "abc", "frameType": 2, "name": "Rapture Loop", "typeLine": "Sapphire Ring",
        "baseType": "Sapphire Ring", "ilvl": 79, "identified": True,
        "implicitMods": ["+20% to [Resistances|Cold Resistance]"],
        "explicitMods": ["+87 to maximum [Life]", "+38% to [Resistances|Fire Resistance]"],
        "extended": {"hashes": {"explicit": [["explicit.life", [0]], ["explicit.fire_res", [1]]]}},
    }
    item = from_trade_json(data, {"stash": {"name": "dump"}})
    assert item.rarity == "Rare" and item.stash_name == "dump"
    assert [(m.kind, m.text, m.stat_id) for m in item.mods] == [
        ("implicit", "+20% to Cold Resistance", None),
        ("explicit", "+87 to maximum Life", "explicit.life"),
        ("explicit", "+38% to Fire Resistance", "explicit.fire_res"),
    ]


def test_trade_hashes_follow_line_order_and_point_at_affixes():
    # Line order differs from affix order, and one affix (index 0) feeds two lines.
    data = {
        "frameType": 2, "name": "X", "typeLine": "Plated Greaves", "baseType": "Plated Greaves",
        "explicitMods": ["+50 to Armour", "+20 to maximum Life", "30% increased Movement Speed"],
        "extended": {
            "mods": {"explicit": [
                {"name": "Hybrid", "tier": "P3", "level": 50},
                {"name": "of Speed", "tier": "S1", "level": 65},
            ]},
            "hashes": {"explicit": [
                ["explicit.armour", [0]], ["explicit.life", [0]], ["explicit.ms", [1]],
            ]},
        },
    }
    mods = from_trade_json(data).mods
    assert [(m.stat_id, m.affix, m.tier, m.level) for m in mods] == [
        ("explicit.armour", "Hybrid", "P3", 50),
        ("explicit.life", "Hybrid", "P3", 50),
        ("explicit.ms", "of Speed", "S1", 65),
    ]


def test_trade_hashes_ignored_when_counts_disagree():
    data = {"frameType": 2, "typeLine": "Ring", "explicitMods": ["+1 to a", "+2 to b"],
            "extended": {"hashes": {"explicit": [["explicit.a", [0]]]}}}
    assert [m.stat_id for m in from_trade_json(data).mods] == [None, None]


def test_trade_mod_lines_as_objects():
    data = {"frameType": 2, "name": "X", "typeLine": "Sapphire Ring", "baseType": "Sapphire Ring",
            "implicitMods": ["+20% to [Resistances|Cold Resistance]"],
            "explicitMods": [
                {"description": "+87 to maximum [Life]", "hash": "explicit.life",
                 "mods": [{"name": "Hale", "tier": "P4", "level": 44, "magnitudes": [{"min": "80", "max": "89"}]}]},
                {"description": "+5 to [Dexterity]", "hash": "explicit.dex", "mods": [{"name": "of the Mongoose", "tier": "S9"}]},
                {"description": "", "hash": "explicit.broken"},
                42,
            ]}
    mods = from_trade_json(data).mods
    assert [(m.kind, m.text, m.stat_id, m.affix, m.tier, m.level) for m in mods] == [
        ("implicit", "+20% to Cold Resistance", None, "", "", None),
        ("explicit", "+87 to maximum Life", "explicit.life", "Hale", "P4", 44),
        ("explicit", "+5 to Dexterity", "explicit.dex", "of the Mongoose", "S9", None),
    ]
