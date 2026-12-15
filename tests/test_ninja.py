import tomllib

import pytest

from poe2pricer.config import update_config_file
from poe2pricer.item import parse_clipboard
from poe2pricer.ninja import Ninja, parse_overview
from poe2pricer.pricing import Pricer

from .conftest import listing

# Shape of poe.ninja's PoE2 exchange overview (trimmed from a real response).
CURRENCY = {
    "core": {"items": [], "rates": {"exalted": 190.4, "chaos": 28.06}, "primary": "divine"},
    "items": [
        {"id": "divine", "name": "Divine Orb", "image": "d.webp"},
        {"id": "chaos", "name": "Chaos Orb", "image": "c.webp"},
        {"id": "annul", "name": "Orb of Annulment", "image": "a.webp"},
        {"id": "exalted", "name": "Exalted Orb", "image": "e.webp"},
    ],
    "lines": [
        {"id": "divine", "primaryValue": 1, "volumePrimaryValue": 78748},
        {"id": "chaos", "primaryValue": 0.03564, "volumePrimaryValue": 78748,
         "sparkline": {"totalChange": -12.5}},
        {"id": "annul", "primaryValue": 0.1853, "volumePrimaryValue": 0.4},
        {"id": "exalted", "primaryValue": 1 / 190.4, "volumePrimaryValue": 17804},
    ],
}


class FakeNinja(Ninja):
    def __init__(self, data=None):
        super().__init__(lambda: "Test", "/nonexistent")
        self.data = data or {}
        self.calls = 0

    def category(self, category):
        self.calls += 1
        raw = self.data.get(category)
        return parse_overview(raw, category) if raw is not None else None


def test_parse_overview_converts_to_exalted():
    prices = {p.id: p for p in parse_overview(CURRENCY, "Currency")}
    assert prices["divine"].ex == pytest.approx(190.4)
    assert prices["chaos"].ex == pytest.approx(6.786, rel=1e-3)
    assert prices["exalted"].ex == pytest.approx(1.0)
    assert prices["chaos"].change_7d == -12.5
    assert prices["annul"].confidence == "low" and prices["divine"].confidence == "high"


def test_listing_prices_in_chaos_use_ninja_rate(api, cfg):
    """The bug behind 7.7 div for a ~1.3 ex helmet: chaos was valued at ~200 ex."""
    api.exchange_responses["chaos"] = {"id": "x", "result": {"a": {"listing": {"offers": [
        {"exchange": {"currency": "exalted", "amount": 200}, "item": {"currency": "chaos", "amount": 1}}]}}}}
    pricer = Pricer(api, cfg, ninja=FakeNinja({"Currency": CURRENCY}))
    assert pricer.listing_price_ex({"price": {"amount": 8, "currency": "chaos"}}) == pytest.approx(54.3, rel=1e-2)
    assert pricer.rate_sources["chaos"] == "poe.ninja"
    assert api.exchange_calls == []  # no trade request needed


def test_falls_back_to_trade_offers_when_ninja_has_nothing(api, cfg):
    api.exchange_responses["chaos"] = {"id": "x", "result": {"a": {"listing": {"offers": [
        {"exchange": {"currency": "exalted", "amount": 7}, "item": {"currency": "chaos", "amount": 1}}]}}}}
    pricer = Pricer(api, cfg, ninja=FakeNinja({}))  # unreachable / league not covered
    assert pricer.rate("chaos") == 7
    assert pricer.rate_sources["chaos"] == "trade bulk offers"


def test_stackable_priced_from_ninja_without_requests(api, cfg):
    text = "Item Class: Stackable Currency\nRarity: Currency\nOrb of Annulment\n--------\nStack Size: 3/20\n"
    api_static = api.static()
    api_static["result"][0]["entries"].append({"id": "annul", "text": "Orb of Annulment"})
    pricer = Pricer(api, cfg, ninja=FakeNinja({"Currency": CURRENCY}))
    res = pricer.price(parse_clipboard(text))
    assert res.method == "poe.ninja" and res.searches_used == 0
    assert res.value_ex == pytest.approx(3 * 0.1853 * 190.4, rel=1e-3)
    assert res.confidence == "low"  # tiny traded volume
    assert api.searches == [] and api.exchange_calls == []


def test_update_config_keeps_comments_and_other_keys(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('# my league\nleague = "Standard"  # note\naccount_name = "Me#1"\n'
                 'listed_stash_names = [\n  "Dump",\n  "x]y",\n]\n# end\nweb_port = 8765\n', encoding="utf-8")
    update_config_file(p, {"league": "Conquerors of Wraeclast", "listed_stash_names": ["Dump", "~price 99 waystone-1"]})
    text = p.read_text(encoding="utf-8")
    data = tomllib.loads(text)
    assert data == {"league": "Conquerors of Wraeclast", "account_name": "Me#1",
                    "listed_stash_names": ["Dump", "~price 99 waystone-1"], "web_port": 8765}
    assert "# my league" in text and "# end" in text


def test_update_config_adds_missing_key(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('league = "Standard"\n', encoding="utf-8")
    update_config_file(p, {"account_name": 'Odd "name"#1'})
    assert tomllib.loads(p.read_text(encoding="utf-8"))["account_name"] == 'Odd "name"#1'


def test_app_settings_saved_and_applied(cfg, tmp_path):
    from poe2pricer.__main__ import App
    p = tmp_path / "config.toml"
    p.write_text('league = "Test"\nlisted_stash_names = ["Dump"]\n', encoding="utf-8")
    cfg.listed_poll_minutes = 0  # no background polling in a test
    app = App(cfg, quiet=True, config_path=p)
    app.pricer.divine_rate = lambda: None  # no network in tests
    app.api.leagues = lambda: {"result": [{"id": "Test", "realm": "poe2"}, {"id": "New", "realm": "poe2"},
                                          {"id": "PoE1 league", "realm": "pc"}]}
    assert app.settings()["leagues"] == ["Test", "New"]
    msg = app.apply_settings({"league": "New", "listed_stash_names": [" Dump ", "10", ""]})
    assert "league changed" in msg
    assert cfg.league == "New" and cfg.listed_stash_names == ["Dump", "10"]
    assert tomllib.loads(p.read_text(encoding="utf-8")) == {"league": "New", "listed_stash_names": ["Dump", "10"]}
    assert app.apply_settings({"league": "New"}) == "nothing changed"


def test_items_priced_with_a_broken_rate_are_requeued(api, cfg, tmp_path):
    from pathlib import Path
    from poe2pricer.pricing import PriceResult
    from poe2pricer.store import Store
    from poe2pricer.worker import Worker
    from .test_item import RARE_RING
    pricer = Pricer(api, cfg, ninja=FakeNinja({"Currency": CURRENCY}))
    store = Store(Path(tmp_path) / "items.json")
    bad = store.add(parse_clipboard(RARE_RING))
    store.set_state(bad.id, "done", PriceResult(status="ok", method="stats", value_ex=1500, comparables=[
        {"amount": 5, "currency": "chaos", "ex": 1000}, {"amount": 1, "currency": "exalted", "ex": 1}]))
    ok = store.add(parse_clipboard(RARE_RING.replace("Item Level: ", "Item Level: 1")))
    store.set_state(ok.id, "done", PriceResult(status="ok", method="stats", value_ex=40, comparables=[
        {"amount": 5, "currency": "chaos", "ex": 36.0}]))  # ordinary drift from 6.79
    worker = Worker(pricer, store, quiet=True)
    assert worker.requeue_stale_rates() == 1
    assert store.get(bad.id).state == "queued" and store.get(ok.id).state == "done"
