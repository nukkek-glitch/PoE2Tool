"""Store persistence, the dump-tab poller and config migration."""

from poe2pricer.config import load_config
from poe2pricer.item import parse_clipboard
from poe2pricer.pricing import PriceResult
from poe2pricer.sources.listed import ListedPoller
from poe2pricer.store import Store
from poe2pricer.worker import Worker

from .test_item import RARE_RING


def trade_result(item_id, tab, x=0, y=0, name="Rapture Loop", price=999, currency="divine"):
    return {"id": item_id,
            "listing": {"stash": {"name": tab, "x": x, "y": y}, "indexed": "2026-12-15T10:00:00Z",
                        "price": {"type": "~price", "amount": price, "currency": currency},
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
    assert snap[e.id]["mods"][0] == {"text": "+20% to Cold Resistance", "kind": "implicit", "tier": "", "level": None, "roll": None,
                                        "potential": None, "best": "", "tiers": None}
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

    total = None

    def search(self, body):
        assert body["query"]["filters"]["trade_filters"]["filters"]["account"]["input"] == "Me#0001"
        return {"id": "acct", "result": list(self.listing_ids), "total": self.total or len(self.listing_ids)}

    def fetch(self, ids, sid):
        self.fetched.extend(ids)
        return [self.data[i] for i in ids]


class NullPricer:
    def cached_rate(self, cur):
        return None

    def rate(self, cur):
        return {"exalted": 1.0}.get(cur)


def make_poller(cfg, tmp_path):
    cfg.listed_stash_names = ["Dump"]
    api = PollAPI()
    store = Store(tmp_path / "items.json")
    worker = Worker(NullPricer(), store, quiet=True)  # not started: we only inspect the queue
    return api, store, worker, ListedPoller(api, cfg, store, worker)


def test_poller_reads_dump_and_shop_and_drops_gone(cfg, tmp_path):
    api, store, worker, poller = make_poller(cfg, tmp_path)
    api.data = {"a": trade_result("a", "Dump", 3, 4), "b": trade_result("b", "Sales"),
                "c": trade_result("c", "Dump", name="Second")}
    api.listing_ids = ["a", "b"]
    poller.poll_once()
    items = {i["key"]: i for i in store.snapshot()}
    assert (items["a"]["source"], items["a"]["stash"], items["a"]["x"], items["a"]["y"]) == ("listed", "Dump", 3, 4)
    assert items["a"]["properties"] == ["Spirit: 143"] and items["a"]["requirements"] == "Level: 52"
    assert items["b"]["source"] == "shop"  # another listed tab = your shop
    assert worker.pending == 2

    api.fetched.clear()
    api.data["a"] = trade_result("a", "Dump", 7, 1)  # moved inside the tab in game
    api.listing_ids = ["a", "b", "c"]
    poller.poll_once()
    assert sorted(api.fetched) == ["a", "b", "c"]  # every check re-reads everything
    items = {i["key"]: i for i in store.snapshot()}
    assert set(items) == {"a", "b", "c"} and (items["a"]["x"], items["a"]["y"]) == (7, 1)

    api.listing_ids = ["b", "c"]  # "a" was vendored
    poller.poll_once()
    assert {i["key"] for i in store.snapshot()} == {"b", "c"}
    assert "1 gone" in poller.status


def test_only_some_listings_visible_removes_nothing(cfg, tmp_path):
    api, store, worker, poller = make_poller(cfg, tmp_path)
    api.data = {"a": trade_result("a", "Dump"), "b": trade_result("b", "Dump")}
    api.listing_ids = ["a", "b"]
    poller.poll_once()
    api.listing_ids = ["b"]
    api.total = 150  # more listings than one search returns
    poller.poll_once()
    assert {i["key"] for i in store.snapshot()} == {"a", "b"}


def test_shop_sale_is_logged_with_prices_and_age(cfg, tmp_path):
    from poe2pricer.sales import SalesLog
    api, store, worker, _ = make_poller(cfg, tmp_path)
    sales, pings = SalesLog(tmp_path / "sales.json"), []
    poller = ListedPoller(api, cfg, store, worker, sales, pings.append)
    api.data = {"s": trade_result("s", "Merchant", price=20, currency="exalted"),
                "m": trade_result("m", "Merchant", name="Mover", price=5, currency="exalted")}
    api.listing_ids = ["s", "m"]
    poller.poll_once()
    api.data["s"] = trade_result("s", "Merchant", price=15, currency="exalted")  # price lowered
    poller.poll_once()
    api.data["m"] = trade_result("m", "Dump", name="Mover", price=5, currency="exalted")
    api.listing_ids = ["m"]  # "s" sold; "m" moved to the dump tab - not a sale
    poller.poll_once()
    assert len(pings) == 1 and sales.seq == 1
    sale = sales.snapshot()["sales"][0]
    assert sale["key"] == "s"
    assert sale["first_price"]["amount"] == 20 and sale["final_price"]["amount"] == 15
    assert sale["final_price"]["ex"] == 15 and sale["days_listed"] > 0
    assert {i["key"]: i["source"] for i in store.snapshot()} == {"m": "listed"}
    assert SalesLog(tmp_path / "sales.json").snapshot()["summary"]["earned_ex"] == 15  # persisted


def test_copied_item_replaced_by_its_listing(cfg, tmp_path):
    api, store, worker, poller = make_poller(cfg, tmp_path)
    copied = parse_clipboard("Item Class: Rings\nRarity: Rare\nRapture Loop\nSapphire Ring\n--------\n"
                             "Item Level: 80\n--------\n+87 to maximum Life\n")
    store.add(copied)
    api.data = {"a": trade_result("a", "Dump")}
    api.listing_ids = ["a"]
    poller.poll_once()
    assert [i["source"] for i in store.snapshot()] == ["listed"]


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


def test_tab_names_match_case_insensitively_and_first_seen_survives_restart(cfg, tmp_path):
    api, store, worker, poller = make_poller(cfg, tmp_path)
    cfg.listed_stash_names = ["dump"]
    cfg.shop_stash_names = ["merchant"]
    api.data = {"a": trade_result("a", " Dump "), "b": trade_result("b", "Sales"), "c": trade_result("c", "MERCHANT")}
    api.listing_ids = ["a", "b", "c"]
    poller.poll_once()
    assert {i["key"]: i["source"] for i in store.snapshot()} == {"a": "listed", "c": "shop"}
    since = store.snapshot()[0]["listed_since"]
    assert poller.tab_counts()[1] == {"Sales": 1}

    store.clear()  # also after Clear / restart the listing keeps its first-seen time
    again = ListedPoller(api, cfg, store, worker)
    again.poll_once()
    assert {i["key"]: i["listed_since"] for i in store.snapshot()}["a"] == since


def test_manual_check_has_a_cooldown(cfg, tmp_path):
    api, store, worker, poller = make_poller(cfg, tmp_path)
    assert poller.poll_now() == "checking…"
    poller.poll_once()
    assert "next manual check possible" in poller.poll_now()
