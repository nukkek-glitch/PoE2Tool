# poe2pricer

A private helper for Path of Exile 2: it tells you which items in your loot are
worth selling and which can go to the vendor, by checking them against the
official trade site (pathofexile.com/trade2).

## Why it doesn't just log in and read your stash

**PoE2 doesn't allow that.** GGG's developer API reference still lists the
stash endpoints as *"Account Stashes (PoE1 only)"*. Sites that let you "log
in with your GGG account" for PoE2 get your profile and characters, not your
stash. The only tools that read private PoE2 stash tabs read the game client's
memory, and that risks your account. This tool doesn't do it.

So there are two ways to get items in:

1. **Dump tab (automatic).** Items in a stash tab that is listed on the trade
   site are searchable by account name, with full item data: icon, size, the
   item's position in the tab and the tab's name. Keep a listed "dump" tab,
   throw loot into it, and the tool checks it every few minutes. New items get
   priced, sold or removed items drop off, and the page shows the tab as a
   grid. See "Setting up the dump tab" below.
2. **Clipboard (Ctrl+C).** Hover an item in game and press Ctrl+C. The tool
   picks the copy up from the clipboard and prices it. This works for any item
   anywhere, including your inventory. It's the same mechanism as Exiled
   Exchange 2 and Sidekick: one keypress per item, nothing automated.

Both run at the same time when you start the exe.

## Install (Windows, .exe)

1. On GitHub, open this repository's **Releases** and download
   `poe2pricer-windows.zip` from the latest one. Unzip it into a folder of its
   own, e.g. `C:\Games\poe2pricer\`. Updating means unzipping over the old
   files: your `config.toml` and saved results stay. Builds of unreleased
   changes are under **Actions → Build Windows exe → Artifacts**.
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

A browser tab opens at http://127.0.0.1:8765.

- **Stash view** shows the dump tab as a grid, with each item where it sits
  in game, coloured by verdict and with its value in the corner. Hover an item
  for a game-style tooltip with its stats, the price, and **the listings the
  price is based on**. Click an item to pin it; from there you can open the
  exact trade search, recheck it, or remove it.
- **List view** shows everything sorted by verdict and value.
- **Rates view** lists the exchange value of every currency, omen, rune,
  essence, soul core, fragment etc. that poe.ninja tracks, in exalted, chaos
  and divine, with the 7-day change. Type in the filter box to narrow it.
- **Settings** changes the league, your account name and which tabs count as
  dump tabs (ticked from the tabs your listings are actually in). It saves to
  `config.toml` and applies immediately. Everything else stays in
  `config.toml`.
- **Copied items** holds what came in via Ctrl+C. When the same item turns up
  in a listed tab, the copy is dropped.
- **Suggested listing price.** Every priced item shows a price that should
  sell: the cheapest comparable listing, but never below 85 % of the estimate,
  rounded down to whole exalted (or divine with one decimal from 1 divine up).
  Pin an item and **Copy price note** puts e.g. `~price 12 exalted` on the
  clipboard, for a public stash tab.

### Your shop (e.g. the Merchant in your hideout)

Listed tabs that aren't dump tabs count as your shop (or set
`shop_stash_names`). The **Shop** page shows each item with your price, the
market estimate, the ratio between them and how long it has been on sale:

- **Colour warnings.** A listing turns yellow after `stale_listing_days`
  (default 3) and gets redder up to three times that age. A price at
  `overpriced_ratio` (default 1.5) times the market estimate or more is coloured
  the same way, redder the further above. The stash grid uses the same colours.
- **"On sale for" counts from when the tool first saw the listing,** so items
  listed before you started the tool look younger than they are.
- **Sales log.** When a shop item disappears from your listings, it's logged
  with when it was listed, how long it was on sale, the price it was first
  listed at, the last price (what it sold for), and the market estimate. A
  summary shows the total earned, the last 7 days and the median time to sell.
  You get a line in the console, a Windows beep (`sale_sound`), a pop-up on the
  page, and with **🔔 Alerts on** a sound and desktop notification too.
- **How your prices sell.** Once at least five logged sales have a market
  estimate, the Shop page shows what they went for compared with the estimate
  (e.g. "0.85×"), and every item tooltip adds an *expected sale* line using that
  ratio. A table splits your listings into below / at / above the estimate,
  with how many sold, how fast, and how many are still waiting. Treat the
  ratio with care: only items that sold have a price, so it leans low, and if
  you always list at the suggested price it mostly measures your own habit.
  The sell-through column is the more honest signal of where buyers stop.
- **"Sold" is a guess.** The trade site doesn't say why a listing vanished. If
  the item moved to another listed tab, the tool notices. If you took it out
  into a private tab, it looks exactly like a sale: use **not sold** on the
  Shop page. Detection lags by the check interval plus the trade site's
  indexing delay (a few minutes).

Results are saved in `.cache/items.json` next to the exe, so you can close the
tool and come back later. **Recheck** (one item, or all) prices again. Prices
older than `reprice_after_hours` are refreshed automatically.

### Setting up the dump tab

1. In `config.toml`, set `account_name` to your full account name including
   the number, e.g. `"Exile#1234"`. It's shown on your pathofexile.com profile,
   and next to your listings on the trade site.
2. In game, make one stash tab public (listed for trade) and give the items a
   **placeholder price nobody would pay**, either through the tab's price
   setting or by naming the tab like `~price 99 waystone-1` (the old
   "tab-name price" convention that poestash.com and similar sites ask for).
   The tool itself doesn't need any special name. Items need a price only
   because the trade site may leave out unpriced items, and then the tool
   can't see them. With a Merchant tab (instant buyout), someone *can* buy at
   that price, so make it absurd.
3. Put the tab's name, **exactly as the trade site shows it**, in
   `listed_stash_names`. If you named the tab `~price 99 waystone-1`, then
   that whole string is its name. Upper and lower case don't matter. You can
   list several tabs: `["Dump", "Dump 2"]`. With `[]`, every listed tab is
   watched.
4. Run `poe2pricer.exe diagnose`. Near the end it prints how many listings it
   sees for your account, then every tab name with "watched" or "not watched"
   next to it. Copy the name from there if unsure.

Things to know:

- **New items show up after a few minutes,** because the trade site indexes
  stash changes with a delay. The tool checks every `listed_poll_minutes`
  (default 10), or click **Check dump tab now**.
- **The trade site returns at most 100 of an account's listings.** If you
  have more than that listed across all tabs, the page header says so, and
  some dump items may not be seen.
- **Every check re-reads all your listings:** items you moved in a tab get
  their new position, items you vendored or took out disappear from the page.
  That costs one search plus one fetch request per 10 listed items (fetches
  have their own, looser rate limit). Nothing is removed while more than 100
  items are listed, because then the tool can't see them all.
- **Mashing Check dump tab now does nothing extra:** it runs at most once a
  minute, and items already priced aren't priced again (they're stored in
  `.cache/items.json`; first-seen times and prices of listings in
  `.cache/listed-state.json`, sales in `.cache/sales.json`). Only **Recheck** /
  **Recheck all** forces new price searches.

### Other commands

```bash
poe2pricer price items.txt
```

This prices item texts saved in a file. Separate items with a line containing
only `====`.

```bash
poe2pricer listed
```

This only watches the dump tab and ignores the clipboard. Add `-v` to any
command to see every trade query in the log.

## How items are priced

| Item | Method |
|---|---|
| Currency, stackables (anything in the trade site's bulk-exchange list) | poe.ninja's price per unit (real trades on the in-game Currency Exchange), multiplied by stack size. No trade search used. Items poe.ninja doesn't track, e.g. waystones, fall back to trade-site bulk offers |
| Uniques | Search by name and base. **Rolls are ignored**, so a perfect roll and a bad roll get the same price |
| Rares, magic items | Search by base type plus the item's modifiers, with minimum = 85 % of your roll. Resistances and life are folded into "total" pseudo stats, so +40 fire / +40 cold matches +40 fire / +40 lightning. **Filler modifiers are left out**: `ignored_stats` in config.toml, e.g. mana regeneration and light radius. Requiring them shrinks the comparables down to a few overpriced items. If nothing matches, it retries with one modifier fewer |
| White bases | Base type and item level, only for item level ≥ 82 |
| Unidentified rares | Not priced (CHECK) |

All prices are converted to exalted orbs. By default the currency rates come
from **poe.ninja**, which builds them from GGG's Currency Exchange data (what
people actually traded in game, refreshed about hourly). That's the same kind
of source price overlays use. If poe.ninja is unreachable or doesn't cover your
league, the tool falls back to the asking prices of trade-site bulk offers,
ignoring bait clusters at the cheap end. Set `rate_source = "trade"` to always
use those. They can be badly off for currencies few people list on the trade
site: in one case they valued chaos at ~200 ex instead of ~7.

**The estimate itself.** Up to 30 of the cheapest comparable listings are
read, one per seller, excluding your own:

1. **Prices quoted in non-currency items are dropped,** e.g. "5645 Waystone
   (Tier 11)": that's a dump-tab placeholder, not a price.
2. **Outliers are culled** around the lower median: anything above 4× it
   (placeholder "~price 999 divine" tabs, wishful thinking), and from four
   listings up anything below ¼ of it (½ for whisper listings, where the
   cheapest are often bait or AFK sellers). With only two or three listings,
   only extreme prices are culled, since there's no telling which one is odd.
   Culled listings stay visible in the tooltip, struck through.
3. **Each listing gets a weight: similarity × freshness.**
   - *Similarity* compares the listing's values with yours on every searched
     stat, scaled by the best value that stat can roll (so 5 points of life
     matter less than 5 % movement speed). Listings with valuable extra
     modifiers you don't have count less too. The tooltip shows it as
     "% match".
   - *Freshness*: a listing up for 5 days counts half as much as a new one,
     for 15 days a quarter. Items that sit unsold for weeks are overpriced by
     definition.
4. **The estimate is the weighted median of the cheapest half** of what's left
   (at least three listings). Asking prices run above what items really sell
   for, so the overall median would be too optimistic. The tooltip also shows
   the median of the (up to five) **closest matches**, listings at 75 % match
   or better.
5. **Confidence** depends on the effective number of listings (a pile of
   stale or dissimilar ones counts as fewer) and how tightly their prices
   agree. The tooltip shows the middle half of the asking prices, so you can
   see the spread yourself.

**Perfect rolls.** Each modifier shows where its value sits in its tier's
range (e.g. "+32% to Cold Resistance 25%"). Perfect ones are shown in blue,
items with at least one get a blue frame in the stash view, and items where
*every* modifier rolled perfectly ("unicorns") glow. This needs the roll
ranges: listed items have them, and so do **Ctrl+Alt+C** copies; plain Ctrl+C
copies don't.

**Modifier tiers and roll ranges.** The game's full affix table (every tier,
its value range, required level and which bases it rolls on) is downloaded
from [RePoE](https://repoe-fork.github.io/poe2/), a community export of the
game files, about 13 MB once a week, shrunk to `.cache/moddata.json` (~1 MB).
The request carries only the generic tool User-Agent. With it, every modifier,
including plain Ctrl+C copies, gets:

- its **tier** (S2 = second-best suffix tier on this base) and the level it
  needs, which drives the low-tier rule below;
- its **roll** inside that tier's range;
- its **potential**: the value compared with the best that modifier can roll
  on this base at this item level ("93% of max 40"). 90 % and up is shown in
  gold. When a search finds nothing, the modifier with the lowest potential is
  dropped first, and similarity uses the best value as its scale.

Potential is measured against the game's possible values, not against what's
on the market, so "93 % of max" is not the same as "top 7 % of listings". The
header shows the download status until the data is ready; without it the tool
works as before.

**Low-tier affixes are left out too.** Trade data includes each affix's tier
and the item level that tier requires. An affix needing less than half the
item's level (`min_mod_level_ratio`, item level capped at 82) counts as low
tier: it doesn't make the item valuable, so it isn't required in the search.
If *every* modifier is low tier or filler, the item goes straight to VENDOR
without spending a search. When a search finds nothing, the weakest affix is
dropped first. The tool deliberately uses the required level rather than the
tier number, because sources disagree on whether PoE2 counts tiers up or down.

For Ctrl+C items, the copied text has no affix levels; the tier table above
fills them in. If it isn't available, **Ctrl+Alt+C** (advanced copy) includes
affix names, and the tool fills in their levels from the listings it has
already fetched (saved in `.cache/affix-levels.json`).

The hover tooltip shows each modifier's tier, greys out the ones that weren't
searched (and why), and lists the comparables behind every estimate. If a price
looks wrong, check whether those listings really are comparable, and adjust
`ignored_stats` or `stat_min_ratio`.

## Limits you should know about

- **Searches are the scarce resource.** GGG's limits allow roughly 5 per
  10 seconds, 15 per minute, 30 per 5 minutes, and **600 per 6 hours**. The
  page header shows how much of the 6-hour allowance is used. A rare takes 1–2
  searches, so the long-run ceiling is about 300–600 items per 6 hours, fewer
  if you also use the trade website, which shares the same allowance.
  Currency and repeat uniques are cheaper: exchange lookups are separate, and
  results are cached for 20 minutes. The limiter stays one request under every
  limit, because going over earns a lockout that grows the more you do it.
- **Rare pricing is a heuristic.** These are asking prices, and "similar rare"
  is fuzzy: the tool doesn't know that one modifier is worth more than
  another, except through the filler list. Treat SELL as "worth a look". A
  rare with no comparables lands on VENDOR. That's usually right, but a
  genuinely rare combination can also have no comparables. Low-confidence
  results show as CHECK.
- **English game client only.** The clipboard parser expects English item text.
- **The trade endpoints are undocumented.** Every price checker uses them,
  but GGG doesn't officially support them. The tool sends an identifying
  User-Agent and follows the rate-limit headers, which is what GGG asks for.

## Untested assumptions

The trade API refuses requests from the server this was developed on, so the
dump-tab source has only been tested against recorded-format fake data. The
assumptions most likely to need adjusting:

- That the account filter returns all of an account's listings, and that
  `listing.stash` carries the tab name and position. `diagnose` shows both.
- That trade results include affix tiers and levels. `diagnose` prints a
  sample, or a warning if they're missing.
- The `misc_filters.corrupted` filter name in trade2 queries.

`poe2pricer -v watch` logs every query and error.

## Development

```bash
pip install -e ".[dev]"
```

```bash
pytest
```

The tests use a scripted fake trade API (`tests/conftest.py`). They don't
touch the network.
