# poe2pricer

A private helper for Path of Exile 2: it tells you which items in your loot are
worth selling and which can go to the vendor, by checking them against the
official trade site (pathofexile.com/trade2).

## Why it doesn't just read your stash

The original plan was: log in, read a "dump" stash tab through GGG's API, price
everything automatically. **PoE2 doesn't allow that.** GGG's developer API
reference still lists the stash endpoints as *"Account Stashes (PoE1 only)"*,
and community tools report the same: no endpoint returns PoE2 stash contents,
with OAuth or a session cookie. The only tools that do read PoE2 stashes read
the game client's memory, and that risks your account. This tool doesn't do it.

So there are two ways to get items in:

1. **Clipboard sweep (`watch`, recommended).** Open your dump tab, hover each
   item and press **Ctrl+C**. That's about one second per item, with no menus
   and no waiting. The tool picks every copy up from the clipboard and prices
   it in the background. A local results page sorts everything into
   SELL / MAYBE / CHECK / VENDOR. It's the same mechanism that Exiled Exchange 2
   and Sidekick use, and it's within GGG's rules: you press one key per item
   and nothing presses keys for you.
2. **Listed items (`listed`, experimental).** Items you list in a Merchant tab
   are searchable on the trade site by account name, with full item data. If
   your dump tab is a Merchant tab with a placeholder price nobody would pay,
   this prices the whole tab with no clicking. I couldn't test this against the
   live site. Also, a mispriced placeholder can actually be bought, so use an
   absurd price.

## Install (Windows, .exe)

1. On GitHub, open this repository's **Actions** tab, then the latest green
   **Build Windows exe** run. Download **poe2pricer-windows** under
   *Artifacts*, and unzip it into a folder of its own, e.g. `C:\Games\poe2pricer\`.
2. Double-click `poe2pricer.exe`. On first run it creates `config.toml` next to
   itself and opens it in Notepad. Set `league`, `account_name` and `contact`,
   save, and close Notepad.
3. Run `poe2pricer.exe diagnose` from a terminal in that folder: click the
   address bar in Explorer, type `cmd` and press Enter. It lists the valid
   league ids, loads the stat catalogue, prices a divine orb and runs one test
   search. **Do this first**: it's the first time the code talks to the real
   trade site (see "Untested assumptions" below).
4. From then on, just double-click `poe2pricer.exe`. It starts in `watch` mode
   and opens the results page.

The exe isn't code-signed, so Windows SmartScreen will warn about an "unknown
publisher" (choose *More info, Run anyway*). Some antivirus programs flag
PyInstaller-built programs in general. The exe is built from this repository's
source by the workflow in `.github/workflows/build-exe.yml`, so you can check
exactly what went into it.

### Running from source instead

You need Python 3.11 or newer. From this folder:

```bash
python -m venv .venv
```

```bash
.venv\Scripts\activate
```

```bash
pip install -e .
```

```bash
poe2pricer diagnose
```

On Linux or macOS, also run `pip install -e ".[clipboard]"`. The first run
creates `config.toml` in the current folder.

## Use

Double-click the exe, or run:

```bash
poe2pricer watch
```

A browser tab opens at http://127.0.0.1:8765. In game, open the dump tab and
Ctrl+C every item. Results fill in as they're priced. Each priced item has a
**trade ↗** link that opens the exact search used, so you can check the
comparables yourself before you list anything.

Other commands:

```bash
poe2pricer price items.txt
```

This prices item texts saved in a file. Separate items with a line containing
only `====`.

```bash
poe2pricer listed
```

This is the experimental listed-items source. Add `-v` to any command to see
every trade query in the log.

## How items are priced

| Item | Method |
|---|---|
| Currency, stackables, waystones (anything in the trade site's bulk-exchange list) | Bulk exchange: median of the 5 cheapest offers per unit, multiplied by stack size |
| Uniques | Search by name and base. **Rolls are ignored**, so a perfect roll and a bad roll get the same price |
| Rares, magic items | Search by base type plus every modifier, with minimum = 85 % of your roll. Resistances and life are folded into "total" pseudo stats, so +40 fire / +40 cold matches +40 fire / +40 lightning. If nothing matches, it retries requiring one fewer modifier, at most 3 searches |
| White bases | Base type and item level, only for item level ≥ 82 |
| Unidentified rares | Not priced (CHECK) |

All prices are converted to exalted orbs using live exchange rates. From the
cheapest 10 listings, it drops bait listings (under half the median of the
cheapest five) and counts one listing per seller. The estimate is the median
of the cheapest five that remain. Your own listings are excluded.

## Limits you should know about

- **Speed is limited by GGG, not by this tool.** Trade searches are heavily
  rate limited, on the order of a few searches per 10 seconds and a few dozen
  per 5 minutes; the exact numbers come from the response headers. A rare
  takes 1–3 searches, plus listing fetches. Expect roughly **5–10 items per
  minute** in practice. Currency and repeat uniques are faster: exchange
  lookups are cheap and results are cached for 20 minutes. The limiter stays
  one request under every limit GGG reports, because going over earns a
  lockout that grows the more you do it. Using the trade website in your
  browser at the same time uses the same limit.
- **Rare pricing is a heuristic.** These are asking prices, not sale prices,
  and "similar rare" is fuzzy. Treat SELL as "worth a look". A rare with no
  comparables lands on VENDOR. That's usually right, but a genuinely rare
  combination can also have no comparables. Low-confidence results show as
  CHECK.
- **English game client only.** The clipboard parser expects English item text.
- **The trade endpoints are undocumented.** Every price checker uses them,
  but GGG doesn't officially support them. The tool sends an identifying
  User-Agent and follows the rate-limit headers, which is what GGG asks for.

## Untested assumptions

I wrote this without access to the live trade API: it refuses requests from
cloud servers. The query and response formats follow the trade site's known
behaviour and other open-source tools. If something is off, it'll most likely
be one of these, and `poe2pricer -v diagnose` or `-v watch` shows the exact
query and error:

- The `misc_filters.corrupted` filter name in trade2 queries.
- The pseudo stat texts ("total Elemental Resistance", "total maximum Life").
  `diagnose` prints whether they were found.
- Whether the trade site accepts requests from a non-browser client without
  `poesessid`.
- Everything in the `listed` source.

## Development

```bash
pip install -e ".[dev]"
```

```bash
pytest
```

The tests use a scripted fake trade API (`tests/conftest.py`). They don't
touch the network.
