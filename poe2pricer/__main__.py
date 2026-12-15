"""Command line entry point.

    poe2pricer watch      # price items as you Ctrl+C them in game (default)
    poe2pricer listed     # EXPERIMENTAL: price every item you have listed on the trade site
    poe2pricer price FILE # price item texts saved in a file (separate items with a blank line + ====)
    poe2pricer diagnose   # check connectivity, league name and rate limits
"""

from __future__ import annotations

import argparse
import logging
import os
import queue
import sys
import threading
import webbrowser
from pathlib import Path

from .config import Config, load_config
from .item import Item, parse_clipboard
from .paths import app_dir, is_frozen, read_resource
from .pricing import Pricer, PriceResult
from .store import Entry, Store
from .tradeapi import TradeAPI, TradeAPIError, user_agent

log = logging.getLogger("poe2pricer")

VERDICT_COLOR = {"SELL": "\033[92m", "MAYBE": "\033[93m", "CHECK": "\033[91m", "VENDOR": "\033[90m"}
RESET = "\033[0m"


def console_line(item: Item, r: PriceResult) -> str:
    value = f"{r.value_ex:8.1f} ex" if r.value_ex is not None else "       – ex"
    color = VERDICT_COLOR.get(r.verdict, "")
    extra = f" [{r.confidence}, {r.listings} listings]" if r.status == "ok" else (f" ({r.notes[0]})" if r.notes else "")
    return f"{color}{r.verdict:6}{RESET} {value}  {item.display_name}{extra}"


class Worker:
    """Prices queued items one at a time (the trade site's rate limits make parallelism pointless)."""

    def __init__(self, pricer: Pricer, store: Store, quiet: bool = False):
        self.pricer, self.store, self.quiet = pricer, store, quiet
        self.q: queue.Queue[Entry] = queue.Queue()
        self.thread = threading.Thread(target=self._run, daemon=True, name="pricer")

    def start(self) -> None:
        self.thread.start()

    def submit(self, item: Item) -> None:
        entry = self.store.add(item)
        if entry is None:
            log.info("already have %s - skipped", item.display_name)
            return
        if not self.quiet:
            print(f"  queued  {item.display_name}")
        self.q.put(entry)

    def _run(self) -> None:
        if self.store.divine_ex is None:
            self.store.divine_ex = self.pricer.divine_rate()
            if self.store.divine_ex:
                print(f"1 divine ≈ {self.store.divine_ex:.1f} exalted")
        while True:
            entry = self.q.get()
            self.store.set_state(entry.id, "pricing")
            try:
                result = self.pricer.price(entry.item)
            except Exception as exc:  # keep the worker alive whatever happens
                log.exception("unexpected error pricing %s", entry.item.display_name)
                result = PriceResult(status="error", verdict="CHECK", notes=[f"internal error: {exc}"])
            self.store.set_state(entry.id, "done", result)
            print(console_line(entry.item, result))
            self.q.task_done()


def build(cfg: Config) -> tuple[TradeAPI, Pricer, Store]:
    api = TradeAPI(cfg)
    return api, Pricer(api, cfg), Store()


def status_fn(cfg: Config, api: TradeAPI, store: Store, worker: Worker):
    def status() -> dict:
        return {"league": cfg.league, "queued": worker.q.unfinished_tasks,
                "rate_limit": api.limiter.status, "divine_ex": store.divine_ex}
    return status


def start_ui(cfg: Config, api: TradeAPI, store: Store, worker: Worker, open_browser: bool) -> None:
    from .web import serve_in_background
    serve_in_background(cfg.web_host, cfg.web_port, store, status_fn(cfg, api, store, worker))
    url = f"http://{cfg.web_host}:{cfg.web_port}/"
    print(f"Results page: {url}")
    if open_browser:
        webbrowser.open(url)


def cmd_watch(cfg: Config, args) -> int:
    from .sources.clipboard import watch_clipboard
    api, pricer, store = build(cfg)
    worker = Worker(pricer, store)
    worker.start()
    start_ui(cfg, api, store, worker, not args.no_browser)
    print(f"League: {cfg.league}. Hover items in game and press Ctrl+C. Ctrl+C here to quit.")
    stop = threading.Event()

    def on_text(text: str) -> None:
        item = parse_clipboard(text)
        if item:
            worker.submit(item)

    try:
        watch_clipboard(on_text, stop)
    except KeyboardInterrupt:
        stop.set()
    return 0


def cmd_listed(cfg: Config, args) -> int:
    from .sources.listed import fetch_listed_items
    api, pricer, store = build(cfg)
    worker = Worker(pricer, store, quiet=True)
    worker.start()
    start_ui(cfg, api, store, worker, not args.no_browser)
    try:
        items = fetch_listed_items(api, cfg)
    except (TradeAPIError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for item in items:
        worker.submit(item)
    print(f"Pricing {len(items)} items. Leave this running; Ctrl+C to quit.")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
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
    api, pricer, store = build(cfg)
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
        res_p = pricer.stats.find_pseudo("total elemental resistance")
        life_p = pricer.stats.find_pseudo("total maximum life")
        print(f"Pseudo stats: resistance={res_p.id if res_p else 'NOT FOUND'}, life={life_p.id if life_p else 'NOT FOUND'}")
        rate = pricer.divine_rate()
        print(f"1 divine ≈ {rate:.1f} exalted" if rate else "!! could not price divine orbs on the exchange")
        q = {"query": {"status": {"option": cfg.listing_status}, "type": "Sapphire Ring",
                       "filters": {"type_filters": {"filters": {"rarity": {"option": "rare"}}}}},
             "sort": {"price": "asc"}}
        data = api.search(q)
        print(f"Test search (rare Sapphire Rings, status={cfg.listing_status}): {data.get('total', 0)} results")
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

    cmd = args.cmd or "watch"
    if cmd == "watch" and not hasattr(args, "no_browser"):
        args.no_browser = False
    handler = {"watch": cmd_watch, "listed": cmd_listed, "price": cmd_price, "diagnose": cmd_diagnose}[cmd]
    return handler(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
