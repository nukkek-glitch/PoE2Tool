"""Command line entry point.

    poe2pricer watch      # price items as you Ctrl+C them in game, and watch your listed
                          # dump tab if account_name is set (default)
    poe2pricer listed     # only watch the listed dump tab
    poe2pricer price FILE # price item texts saved in a file (separate items with a blank line + ====)
    poe2pricer diagnose   # check connectivity, league name and rate limits
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

from .config import Config, load_config, update_config_file
from .item import Item, from_trade_json, parse_clipboard
from .paths import app_dir, is_frozen, read_resource
from .moddata import ModData
from .pricing import Pricer, robust_ratio
from .sales import SalesLog
from .sources.listed import ListedPoller
from .store import Store
from .tradeapi import TradeAPI, TradeAPIError, user_agent
from .worker import Worker, console_line

log = logging.getLogger("poe2pricer")

class App:
    """Everything the long-running modes share."""

    def __init__(self, cfg: Config, quiet: bool = False, config_path: Path | None = None):
        self.cfg = cfg
        self.config_path = config_path
        self.api = TradeAPI(cfg)
        self.moddata = ModData(cfg.cache_dir)
        self.pricer = Pricer(self.api, cfg, moddata=self.moddata)
        self.store = Store(Path(cfg.cache_dir) / "items.json")
        self.moddata.load_in_background(self._on_moddata)
        self.worker = Worker(self.pricer, self.store, quiet=quiet)
        self.sales = SalesLog(Path(cfg.cache_dir) / "sales.json")
        self.poller: ListedPoller | None = None

    def start_poller(self) -> bool:
        if not self.cfg.account_name or self.cfg.listed_poll_minutes <= 0:
            return False
        self.poller = ListedPoller(self.api, self.cfg, self.store, self.worker, self.sales, self._on_sale)
        self.poller.start()
        tabs = ", ".join(self.cfg.listed_stash_names) or "all tabs"
        print(f"Watching listings of {self.cfg.account_name} ({tabs}) every {self.cfg.listed_poll_minutes} min.")
        return True

    def _open_shop_listings(self) -> list[tuple[float, float, float | None]]:
        now = time.time()
        return [(e.item.price_ex, e.result.value_ex,
                 (now - e.item.listed_since) / 86400 if e.item.listed_since else None)
                for e in self.store.entries(("shop",))
                if e.result and e.result.value_ex and e.item.price_ex]

    def sales_snapshot(self) -> dict:
        return self.sales.snapshot(self._open_shop_listings())

    def _on_moddata(self) -> None:
        """Tier data just arrived: give items already in the store their tiers and potential."""
        n = self.store.update_items(lambda it: self.moddata.annotate(it) > 0)
        log.info("%s; annotated %d stored items", self.moddata.status, n)

    def _on_sale(self, sale: dict) -> None:
        price = sale.get("final_price") or {}
        days = sale.get("days_listed")
        print(f"\a  SOLD?  {sale['name']} for {price.get('amount')} {price.get('currency')}"
              + (f" after {days:.1f} days" if days is not None else ""))
        if self.cfg.sale_sound and sys.platform == "win32":
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except Exception:
                pass

    def _calibration_summary(self) -> dict:
        cal = self.sales_snapshot()["calibration"]
        return {k: cal[k] for k in ("n", "ratio", "ratio_low", "ratio_high", "min_sales")}

    def status(self) -> dict:
        return {
            "league": self.cfg.league,
            "queued": self.worker.pending,
            "rate_limit": self.api.limiter.status,
            "budget": self.api.limiter.budget_text("search"),
            "divine_ex": self.store.divine_ex,
            "chaos_ex": self.pricer.cached_rate("chaos"),
            "rate_source": self.pricer.rate_sources.get("divine", ""),
            "poller": self.poller.status if self.poller else "",
            "polling": bool(self.poller),
            "sell_threshold_ex": self.cfg.sell_threshold_ex,
            "stale_listing_days": self.cfg.stale_listing_days,
            "overpriced_ratio": self.cfg.overpriced_ratio,
            "moddata": self.moddata.status,
            "sales_seq": self.sales.seq,
            "last_sale": self.sales.last(),
            "calibration": self._calibration_summary(),
        }

    def recheck(self, entry_id: int | None) -> None:
        for eid in ([entry_id] if entry_id is not None else self.store.all_ids()):
            self.worker.requeue(eid)

    def poll_now(self) -> str:
        if not self.poller:
            return "dump tab watching is off (set account_name in config.toml)"
        return self.poller.poll_now()

    # ------------------------------------------------------------ settings
    def settings(self) -> dict:
        try:
            leagues = [l.get("id") for l in self.api.leagues().get("result", [])
                       if l.get("id") and l.get("realm", "poe2") == "poe2"]
        except TradeAPIError as exc:
            log.warning("could not load the league list: %s", exc)
            leagues = []
        if self.cfg.league not in leagues:
            leagues.insert(0, self.cfg.league)
        watched, other = self.poller.tab_counts() if self.poller else ({}, {})
        tabs = {**other, **watched}
        for name in self.cfg.listed_stash_names:
            tabs.setdefault(name, 0)
        return {"league": self.cfg.league, "leagues": leagues, "account_name": self.cfg.account_name,
                "listed_stash_names": self.cfg.listed_stash_names, "tabs": tabs,
                "can_save": self.config_path is not None}

    def apply_settings(self, new: dict) -> str:
        """Change league / account / watched tabs: saved to config.toml and applied at once."""
        updates: dict = {}
        league = new.get("league")
        if isinstance(league, str) and league.strip() and league.strip() != self.cfg.league:
            updates["league"] = league.strip()
        account = new.get("account_name")
        if isinstance(account, str) and account.strip() != self.cfg.account_name:
            updates["account_name"] = account.strip()
        tabs = new.get("listed_stash_names")
        if isinstance(tabs, list):
            tabs = [t.strip() for t in tabs if isinstance(t, str) and t.strip()]
            if tabs != self.cfg.listed_stash_names:
                updates["listed_stash_names"] = tabs
        if not updates:
            return "nothing changed"
        if self.config_path is None:
            return "settings can't be saved in this mode"
        update_config_file(self.config_path, updates)
        for key, value in updates.items():
            setattr(self.cfg, key, value)
        msgs = ["saved to config.toml"]
        if "league" in updates:
            self.pricer.reset_rates()
            self.store.divine_ex = None
            threading.Thread(target=self._refresh_divine, daemon=True).start()
            msgs.append("league changed - use Recheck all to re-price items from the old league")
        if self.poller:
            self.poller.trigger.set()  # look at the listings again with the new settings
        elif self.cfg.account_name and self.start_poller():
            msgs.append("dump tab watching started")
        return "; ".join(msgs)

    def _refresh_divine(self) -> None:
        self.store.divine_ex = self.pricer.divine_rate()

    def rates(self) -> dict:
        if not self.pricer.ninja:
            return {"source": "trade", "items": [], "message": "rate_source is \"trade\": no rate table"}
        items = [p.to_dict() for p in self.pricer.ninja.all()]
        msg = "" if items else "poe.ninja has no data for this league (or is unreachable)"
        return {"source": "poe.ninja", "items": items, "message": msg,
                "divine_ex": self.store.divine_ex, "chaos_ex": self.pricer.rate("chaos")}

    def start_ui(self, open_browser: bool) -> None:
        from .web import serve_in_background
        serve_in_background(self.cfg.web_host, self.cfg.web_port, self)
        url = f"http://{self.cfg.web_host}:{self.cfg.web_port}/"
        print(f"Results page: {url}")
        if open_browser:
            webbrowser.open(url)


def wait_forever() -> None:
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass


def cmd_watch(cfg: Config, args) -> int:
    from .sources.clipboard import watch_clipboard
    app = App(cfg, config_path=getattr(args, "config_path", None))
    app.worker.start()
    app.start_ui(not args.no_browser)
    polling = app.start_poller()
    if not polling and not cfg.account_name:
        print("Tip: set account_name in config.toml to also watch a listed dump tab automatically.")
    print(f"League: {cfg.league}. Hover items in game and press Ctrl+C. Ctrl+C here to quit.")
    stop = threading.Event()

    def on_text(text: str) -> None:
        item = parse_clipboard(text)
        if item:
            app.worker.submit(item)

    try:
        watch_clipboard(on_text, stop)
    except KeyboardInterrupt:
        stop.set()
    except RuntimeError as exc:  # no clipboard access on this system
        print(f"clipboard watching unavailable: {exc}")
        if not polling:
            return 1
        wait_forever()
    return 0


def cmd_listed(cfg: Config, args) -> int:
    if not cfg.account_name:
        print("error: set account_name in config.toml (e.g. \"Exile#1234\") first", file=sys.stderr)
        return 1
    if cfg.listed_poll_minutes <= 0:
        cfg.listed_poll_minutes = 10
    app = App(cfg, quiet=True, config_path=getattr(args, "config_path", None))
    app.worker.start()
    app.start_ui(not args.no_browser)
    app.start_poller()
    print("Leave this running; Ctrl+C to quit.")
    wait_forever()
    return 0


def split_items(text: str) -> list[str]:
    chunks, current = [], []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line.strip() == "====":
            chunks.append("\n".join(current))
            current = []
        else:
            current.append(line)
    chunks.append("\n".join(current))
    return [c.strip() for c in chunks if c.strip()]


def cmd_price(cfg: Config, args) -> int:
    moddata = ModData(cfg.cache_dir)
    moddata.load()
    pricer = Pricer(TradeAPI(cfg), cfg, moddata=moddata)
    texts = split_items(Path(args.file).read_text(encoding="utf-8"))
    items = [i for i in (parse_clipboard(t) for t in texts) if i]
    if not items:
        print("no item texts found (each must start with 'Item Class:')", file=sys.stderr)
        return 1
    for item in items:
        print(console_line(item, pricer.price(item)))
    return 0


def cmd_diagnose(cfg: Config, args) -> int:
    api = TradeAPI(cfg)
    print(f"User-Agent: {user_agent(cfg)}")
    print(f"POESESSID set: {'yes' if cfg.poesessid else 'no'}")
    ok = True
    try:
        leagues = [lg.get("id") for lg in api.leagues().get("result", [])
                   if lg.get("realm") in (None, "poe2")]
        print(f"Trade leagues: {', '.join(leagues)}")
        if cfg.league not in leagues:
            print(f"!! configured league {cfg.league!r} is not in that list - fix `league` in config.toml")
            ok = False
    except TradeAPIError as exc:
        print(f"!! could not load leagues: {exc}")
        return 1
    try:
        pricer = Pricer(api, cfg)
        print(f"Stat catalogue: {len(pricer.stats)} stats; exchange catalogue: {len(pricer.static)} entries; "
              f"{len(pricer.bases)} base types")
        res_p = pricer.stats.total_resistance_pseudo()
        life_p = pricer.stats.total_life_pseudo()
        print(f"Pseudo stats: resistance={res_p.id if res_p else 'NOT FOUND'} ({res_p.text if res_p else ''}), "
              f"life={life_p.id if life_p else 'NOT FOUND'}")
        moddata = ModData(cfg.cache_dir)
        moddata.load()
        print(moddata.status.capitalize() + (" (from repoe-fork.github.io)" if moddata.ready else ""))
        for cur in ("divine", "chaos"):
            ratios, _ = pricer.exchange_ratios(cur)
            if ratios:
                print(f"Trade bulk offers, exalted per {cur} (cheapest first): "
                      f"{', '.join(f'{r:g}' for r in ratios[:12])} -> {robust_ratio(ratios):.4g}")
            else:
                print(f"!! no {cur} offers on the trade site's bulk exchange")
            ninja = pricer.ninja.currency(cur) if pricer.ninja else None
            if ninja:
                print(f"poe.ninja (Currency Exchange): 1 {cur} ≈ {ninja.ex:.4g} exalted")
            elif pricer.ninja:
                print(f"!! poe.ninja has no {cur} rate for league {cfg.league!r}")
        q = {"query": {"status": {"option": cfg.listing_status}, "type": "Sapphire Ring",
                       "stats": [{"type": "and", "filters": []}],
                       "filters": {"type_filters": {"filters": {"rarity": {"option": "rare"}}}}},
             "sort": {"price": "asc"}}
        data = api.search(q)
        print(f"Test search (rare Sapphire Rings, status={cfg.listing_status}): {data.get('total', 0)} results")
        if data.get("result"):
            describe_trade_sample(api, data, cfg)
        if cfg.account_name:
            diagnose_listings(api, cfg)
    except TradeAPIError as exc:
        print(f"!! {exc}")
        if exc.body:
            print(exc.body[:500])
        ok = False
    for kind, headers in api.last_headers.items():
        rl = {k: v for k, v in headers.items() if k.lower().startswith("x-rate-limit")}
        if rl:
            print(f"Rate limits ({kind}): " + "; ".join(f"{k}={v}" for k, v in rl.items()))
    print("All good." if ok else "Some checks failed - see above.")
    return 0 if ok else 1


def _enable_windows_colors() -> None:
    """Let the classic Windows console show the coloured verdicts instead of escape codes."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        pass


def diagnose_listings(api: TradeAPI, cfg: Config) -> None:
    """Which of the account's listings the trade site returns, and in which tabs."""
    from .sources.listed import account_query, wanted_tab
    variants = [("default", None), ("any sale type", "any"), ("unpriced only", "unpriced")]
    best: dict | None = None
    for label, sale_type in variants:
        try:
            data = api.search(account_query(cfg.account_name, sale_type))
        except TradeAPIError as exc:
            print(f"Your listings ({label}): rejected - {exc}")
            continue
        print(f"Your listings ({label}): {data.get('total', 0)} items")
        if best is None or data.get("total", 0) > best.get("total", 0):
            best = data
    if not best or not best.get("result"):
        print("!! the trade site shows no listings for this account. Check account_name (with #1234) "
              "and that the tab is public / the items are listed.")
        return
    tabs: dict[str, int] = {}
    for r in api.fetch(best["result"], best.get("id", "")):
        listing = r.get("listing") or {}
        tab = (listing.get("stash") or {}).get("name") or "(no tab name)"
        tabs[tab] = tabs.get(tab, 0) + 1
    for tab, n in sorted(tabs.items(), key=lambda t: -t[1]):
        mark = "watched" if wanted_tab(cfg, tab) else "not watched"
        print(f"  tab {tab!r}: {n} items ({mark})")
    missing = [t for t in cfg.listed_stash_names if not any(wanted_tab(Config(listed_stash_names=[t]), x) for x in tabs)]
    if missing:
        print(f"!! no listings found in {missing} - is that tab public, and do its items have a price?")


def describe_trade_sample(api: TradeAPI, data: dict, cfg: Config) -> None:
    """Show where (and whether) trade results carry affix tiers, and save one raw result."""
    import json
    raw = (api.fetch(data["result"][:1], data.get("id", "")) or [{}])[0]
    path = Path(cfg.cache_dir) / "trade-sample.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    item = raw.get("item") or {}
    ext = item.get("extended") or {}
    explicit = item.get("explicitMods") or []
    first = explicit[0] if explicit else None
    print(f"Sample item: explicitMods are {type(first).__name__ if first is not None else 'missing'}; "
          f"extended keys: {sorted(ext)}; extended.mods keys: {sorted(ext.get('mods') or {})}")
    print(f"  first explicit mod: {json.dumps(first)[:300]}")
    parsed = from_trade_json(item)
    tiers = [f"{m.tier or '?'}/lvl {m.level if m.level is not None else '?'}: {m.text}"
             for m in parsed.mods if m.kind == "explicit"][:4]
    print("  parsed: " + ("; ".join(tiers) or "no explicit mods"))
    if any(m.level is not None for m in parsed.mods):
        print("Affix levels present - low-tier filtering is active.")
    elif any(m.tier for m in parsed.mods):
        print("!! tiers present but no affix levels - low-tier filtering inactive (send this output to the developer)")
    else:
        print("!! no affix tier data found - low-tier filtering inactive (send this output to the developer)")
    print(f"  raw sample saved to {path}")


def main(argv: list[str] | None = None) -> int:
    _enable_windows_colors()
    parser = argparse.ArgumentParser(prog="poe2pricer", description="Price PoE2 items against the trade site.")
    parser.add_argument("-c", "--config", default=None,
                        help="config file (default: config.toml next to the program)")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging (shows trade queries)")
    sub = parser.add_subparsers(dest="cmd")
    p_watch = sub.add_parser("watch", help="price items as you Ctrl+C them in game (default)")
    p_watch.add_argument("--no-browser", action="store_true")
    p_listed = sub.add_parser("listed", help="EXPERIMENTAL: price your items listed on the trade site")
    p_listed.add_argument("--no-browser", action="store_true")
    p_price = sub.add_parser("price", help="price item texts from a file")
    p_price.add_argument("file")
    sub.add_parser("diagnose", help="check connectivity, league and rate limits")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    config_path = Path(args.config) if args.config else app_dir() / "config.toml"
    if not config_path.exists():
        config_path.write_bytes(read_resource("config.example.toml"))
        print(f"First run: created {config_path}")
        print("Set `league` (and `account_name`, `contact`) in it, then start poe2pricer again.")
        print("Tip: `poe2pricer diagnose` lists the valid league names.")
        if is_frozen() and sys.platform == "win32":
            os.startfile(config_path)  # opens it in Notepad (or the default .toml editor)
        return 3
    try:
        cfg = load_config(config_path)
    except ValueError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    # A relative cache folder lives next to the config file, not wherever the program was started from.
    if not Path(cfg.cache_dir).is_absolute():
        cfg.cache_dir = str(config_path.resolve().parent / cfg.cache_dir)

    args.config_path = config_path
    cmd = args.cmd or "watch"
    if cmd == "watch" and not hasattr(args, "no_browser"):
        args.no_browser = False
    handler = {"watch": cmd_watch, "listed": cmd_listed, "price": cmd_price, "diagnose": cmd_diagnose}[cmd]
    return handler(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
