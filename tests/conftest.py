"""Shared fixtures: a small stat/exchange/items catalogue and a scripted fake trade API.

The catalogue entries mimic the shape of /api/trade2/data/*; the ids are made up.
"""

from __future__ import annotations

import pytest

from poe2pricer.config import Config

STATS = {"result": [
    {"id": "pseudo", "label": "Pseudo", "entries": [
        {"id": "pseudo.pseudo_total_elemental_resistance", "text": "+#% total Elemental Resistance", "type": "pseudo"},
        {"id": "pseudo.pseudo_total_life", "text": "+# total maximum Life", "type": "pseudo"},
        {"id": "pseudo.pseudo_total_fire_resistance", "text": "+#% total to Fire Resistance", "type": "pseudo"},
        # The decoy that the first version wrongly picked (it counts resistance mods):
        {"id": "pseudo.pseudo_count_elemental_resistances", "text": "# total Elemental Resistances", "type": "pseudo"},
    ]},
    {"id": "explicit", "label": "Explicit", "entries": [
        {"id": "explicit.life", "text": "+# to maximum Life", "type": "explicit"},
        {"id": "explicit.fire_res", "text": "+#% to Fire Resistance", "type": "explicit"},
        {"id": "explicit.cold_res", "text": "+#% to Cold Resistance", "type": "explicit"},
        {"id": "explicit.light_res", "text": "+#% to Lightning Resistance", "type": "explicit"},
        {"id": "explicit.dex", "text": "+# to Dexterity", "type": "explicit"},
        {"id": "explicit.ms", "text": "#% increased Movement Speed", "type": "explicit"},
        {"id": "explicit.armour_local", "text": "#% increased Armour (Local)", "type": "explicit"},
        {"id": "explicit.armour_global", "text": "#% increased Armour", "type": "explicit"},
        {"id": "explicit.phys_local", "text": "Adds # to # Physical Damage (Local)", "type": "explicit"},
        {"id": "explicit.phys_global", "text": "Adds # to # Physical Damage to Attacks", "type": "explicit"},
        {"id": "explicit.mana_cost", "text": "#% increased Mana Cost of Skills", "type": "explicit"},
        {"id": "explicit.light_radius", "text": "#% increased Light Radius", "type": "explicit"},
        {"id": "explicit.mana_regen", "text": "#% increased Mana Regeneration Rate", "type": "explicit"},
        {"id": "explicit.ally_phys", "text": "Allies in your Presence deal # to # added Attack Physical Damage", "type": "explicit"},
        {"id": "explicit.spirit_local", "text": "#% increased Spirit (Local)", "type": "explicit"},
        {"id": "explicit.allocates", "text": "Allocates #", "type": "explicit", "option": {"options": []}},
    ]},
    {"id": "implicit", "label": "Implicit", "entries": [
        {"id": "implicit.cold_res", "text": "+#% to Cold Resistance", "type": "implicit"},
    ]},
    {"id": "fractured", "label": "Fractured", "entries": [
        {"id": "fractured.life", "text": "+# to maximum Life", "type": "fractured"},
    ]},
]}

STATIC = {"result": [
    {"id": "Currency", "label": "Currency", "entries": [
        {"id": "exalted", "text": "Exalted Orb"},
        {"id": "divine", "text": "Divine Orb"},
        {"id": "chaos", "text": "Chaos Orb"},
        {"id": "regal", "text": "Regal Orb"},
    ]},
    {"id": "Waystones", "label": "Waystones", "entries": [
        {"id": "waystone-15", "text": "Waystone (Tier 15)"},
    ]},
]}

ITEMS = {"result": [
    {"id": "accessory", "label": "Accessories", "entries": [
        {"type": "Sapphire Ring", "text": "Sapphire Ring"},
        {"type": "Ring", "text": "Ring"},
        {"name": "Ming's Heart", "type": "Amethyst Ring", "text": "Ming's Heart Amethyst Ring", "flags": {"unique": True}},
    ]},
    {"id": "armour", "label": "Armour", "entries": [
        {"type": "Plated Greaves", "text": "Plated Greaves"},
    ]},
]}


def listing(amount, currency="exalted", account="seller"):
    return {"listing": {"price": {"type": "~price", "amount": amount, "currency": currency},
                        "account": {"name": account}}, "item": {}}


def offer(pay, get, stock=100, have="exalted"):
    return {"listing": {"offers": [{"exchange": {"currency": have, "amount": pay},
                                    "item": {"currency": "x", "amount": get, "stock": stock}}]}}


class FakeAPI:
    """Records queries; answers from scripted lists."""

    def __init__(self):
        self.searches: list[dict] = []
        self.search_responses: list[dict] = []
        self.fetch_responses: dict[str, list[dict]] = {}
        self.exchange_responses: dict[str, dict] = {}
        self.exchange_calls: list[tuple] = []

    def stats(self):
        return STATS

    def static(self):
        return STATIC

    def items(self):
        return ITEMS

    def search(self, body):
        self.searches.append(body)
        if not self.search_responses:
            return {"id": f"s{len(self.searches)}", "result": [], "total": 0}
        return self.search_responses.pop(0)

    def fetch(self, ids, search_id):
        return self.fetch_responses.get(search_id, [])[: len(ids)]

    def exchange(self, have, want):
        self.exchange_calls.append((tuple(have), tuple(want)))
        return self.exchange_responses.get(want[0], {"id": "ex", "result": {}})

    def search_url(self, sid):
        return f"https://trade/{sid}"

    def exchange_url(self, sid):
        return f"https://exchange/{sid}"


@pytest.fixture
def cfg(tmp_path):
    return Config(league="Test", account_name="Me#0001", cache_dir=str(tmp_path / "cache"), rate_source="trade")


@pytest.fixture
def api():
    return FakeAPI()
