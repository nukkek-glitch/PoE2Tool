"""Store persistence, the dump-tab poller and config migration."""

from poe2pricer.config import load_config
from poe2pricer.item import parse_clipboard
from poe2pricer.pricing import PriceResult
from poe2pricer.sources.listed import ListedPoller
from poe2pricer.store import Store
from poe2pricer.worker import Worker

from .test_item import RARE_RING


def trade_result(item_id, tab, x=0, y=0, name="Rapture Loop"):
    return {"id": item_id,
            "listing": {"stash": {"name": tab, "x": x, "y": y}, "indexed": "2026-12-15T10:00:00Z",
                        "price": {"type": "~price", "amount": 999, "currency": "divine"},
                        "account": {"name": "Me#0001"}},
            "item": {"id": item_id, "frameType": 2, "name": name, "typeLine": "Sapphire Ring",
                     "baseType": "Sapphire Ring", "icon": "https://web.poecdn.com/x.png", "w": 1, "h": 1,
                     "ilvl": 80, "explicitMods": ["+87 to maximum [Life]"],
                     "properties": [{"name": "Spirit", "values": [["143", 1]], "displayMode": 0}],
                     "requirements": [{"name": "Level", "values": [["52", 0]]}]}}


def test_store_survives_restart(tmp_path):
    path = tmp_path / "items.json"
    store = Store(path)
    e = store.add(parse_clipboard(RARE_RING))
    store.set_state(e.id, "done", PriceResult(status="ok", value_ex=12.5, verdict="SELL",
                                              comparables=[{"amount": 12, "currency": "exalted", "ex": 12}]))
    pending = store.add(parse_clipboard(RARE_RING.replace("Rapture", "Other")))
    store.set_state(pending.id, "pricing")  # program closed mid-price

    again = Store(path)
    snap = {d["id"]: d for d in again.snapshot()}
    assert snap[e.id]["result"]["value_ex"] == 12.5
    assert snap[e.id]["mods"][0] == {"text": "+20% to Cold Resistance", "kind": "implicit", "tier": "", "level": None}
    assert snap[pending.id]["state"] == "queued"  # will be priced again
    assert again.add(parse_clipboard(RARE_RING)) is None  # duplicate still detected
    assert again.add(parse_clipboard(RARE_RING.replace("Rapture", "Third"))).id == pending.id + 1


def test_corrupt_store_file_is_set_aside(tmp_path):
    path = tmp_path / "items.json"
    path.write_text("{not json")
    store = Store(path)
    assert store.snapshot() == []
    assert (tmp_path / "items.broken.json").exists()


class PollAPI:
    def __init__(self):
        self.listing_ids = []
        self.data = {}
        self.fetched = []

    def search(self, body):
        assert body["query"]["filters"]["trade_filters"]["filters"]["account"]["input"] == "Me#0001"
        return {"id": "acct", "result": list(self.listing_ids), "total": len(self.listing_ids)}

    def fetch(self, ids, sid):
        self.fetched.extend(ids)
        return [self.data[i] for i in ids]


class NullPricer:
    def cached_rate(self, cur):
        return None


def make_poller(cfg, tmp_path):
    cfg.listed_stash_names = ["Dump"]
    api = PollAPI()
    store = Store(tmp_path / "items.json")
    worker = Worker(NullPricer(), store, quiet=True)  # not started: we only inspect the queue
    return api, store, worker, ListedPoller(api, cfg, store, worker)


def test_poller_adds_new_skips_other_tabs_and_drops_gone(cfg, tmp_path):
    api, store, worker, poller = make_poller(cfg, tmp_path)
    api.data = {"a": trade_result("a", "Dump", 3, 4), "b": trade_result("b", "Sales"),
                "c": trade_result("c", "Dump", name="Second")}
    api.listing_ids = ["a", "b"]
    poller.poll_once()
    items = store.snapshot()
    assert [(i["key"], i["stash"], i["x"], i["y"], i["icon"]) for i in items] == [
        ("a", "Dump", 3, 4, "https://web.poecdn.com/x.png")]
    assert items[0]["properties"] == ["Spirit: 143"] and items[0]["requirements"] == "Level: 52"
    assert worker.pending == 1

    api.fetched.clear()
    api.listing_ids = ["a", "b", "c"]
    poller.poll_once()
    assert api.fetched == ["c"]  # "a" already known, "b" remembered as another tab
    assert {i["key"] for i in store.snapshot()} == {"a", "c"}

    api.listing_ids = ["c"]  # "a" was sold or moved
    poller.poll_once()
    assert {i["key"] for i in store.snapshot()} == {"c"}
    assert "1 gone" in poller.status


def test_poller_requeues_stale_prices(cfg, tmp_path):
    api, store, worker, poller = make_poller(cfg, tmp_path)
    cfg.reprice_after_hours = 1
    api.data = {"a": trade_result("a", "Dump")}
    api.listing_ids = ["a"]
    poller.poll_once()
    eid = store.snapshot()[0]["id"]
    store.set_state(eid, "done", PriceResult(status="ok", priced_at=0))  # priced long ago
    worker._pending.clear()
    poller.poll_once()
    assert store.get(eid).state == "queued" and worker.pending == 1
    assert "1 re-pricing" in poller.status


def test_old_config_key_still_loads(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('league = "Standard"\nlisted_stash_name = "Dump"\n')
    assert load_config(p).listed_stash_names == ["Dump"]


def test_config_list_validation(tmp_path):
    import pytest
    p = tmp_path / "config.toml"
    p.write_text('ignored_stats = "light radius"\n')
    with pytest.raises(ValueError):
        load_config(p)


def test_poller_asks_for_unpriced_listings_and_falls_back_on_400(cfg, tmp_path):
    from poe2pricer.tradeapi import TradeAPIError
    api, store, worker, poller = make_poller(cfg, tmp_path)
    bodies = []
    plain_search = api.search

    def search(body):
        bodies.append(body)
        if "sale_type" in body["query"]["filters"]["trade_filters"]["filters"]:
            raise TradeAPIError("bad query", 400, "")
        return plain_search(body)

    api.search = search
    poller.poll_once()
    poller.poll_once()
    sale = ["sale_type" in b["query"]["filters"]["trade_filters"]["filters"] for b in bodies]
    assert sale == [True, False, False]  # rejected once, then not tried again


def test_tab_names_match_case_insensitively_and_survive_restart(cfg, tmp_path):
    api, store, worker, poller = make_poller(cfg, tmp_path)
    cfg.listed_stash_names = ["dump"]
    api.data = {"a": trade_result("a", " Dump "), "b": trade_result("b", "Sales")}
    api.listing_ids = ["a", "b"]
    poller.poll_once()
    assert [i["key"] for i in store.snapshot()] == ["a"]

    api.fetched.clear()
    again = ListedPoller(api, cfg, store, worker)  # restart: "b" is remembered as another tab
    again.poll_once()
    assert api.fetched == []


def test_manual_check_has_a_cooldown(cfg, tmp_path):
    api, store, worker, poller = make_poller(cfg, tmp_path)
    assert poller.poll_now() == "checking…"
    poller.poll_once()
    assert "next manual check possible" in poller.poll_now()
