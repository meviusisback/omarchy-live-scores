<div align="center">

# Live Scores

**Live scores of your favorite teams in the Omarchy bar — logos, score and clock at a glance, the last result kept on the bar for about a day, or until you dismiss it, FlashScore-style stats, fixtures and news in the panel.**

[![License: MIT](https://img.shields.io/github/license/meviusisback/omarchy-live-scores)](LICENSE)
![Version](https://img.shields.io/badge/version-1.6.8-blue)
![Linux](https://img.shields.io/badge/linux-supported-1793d1)

![Live Scores panel: a finished match with its full-time stats, the Full time block and the FT marker](preview.png)
![Live Scores feature card (older artwork, Italian and pre-1.6.0)](live-scores-infographic.png)

</div>

## Why

Following your teams shouldn't mean keeping a browser tab open. Live Scores puts the current score in the bar — logos, score and clock at a glance; on a goal the digits lean in and settle and briefly take the theme accent, the movement off when the shell's animations are off or `goalBumpEnabled` is `false` (the accent still marks the change) — and the full match story one click away in the panel: stats, timeline, lineups or starters, commentary, upcoming fixtures, results and news. When nothing is live but a match just ended, the bar keeps that result for about a day with a ✓ and `FT` (soccer) or `Final` (basketball, hockey), so you never have to reopen a browser to check how it went. With neither, the bar quietly shows a ball ``; your favorite teams sit behind `4` and the Teams tab, and the other settings live in the widget's `shell.json` entry.

## Features

- **In the bar** — while a favorite is playing: team logos, score and clock (`INT 2–1 FIO 67'`, `LAL 98–101 BOS Q3 5:23`). On a goal the score **leans in and settles**, taking the theme accent for a moment, in the bar and in the panel row for that match; the movement is off when the shell's own animations are off, or with `goalBumpEnabled` set to `false` (the accent still marks the change).
- **Readable on any bar** — the bar glyphs, the clock and the finished `FT` are drawn in the bar's own ink (`barForeground`), and the live mark keeps the theme's red only where that red holds 4.5:1 against the bar surface; where it does not, the mark is the bar ink. A light or clear bar no longer swallows the score. The panel keeps the theme's own text colour, because it sits on its own surface.
- **Result stays on the bar** — when no match is live, the most recent final stays visible with a ✓ and `FT` / `Final` in the dim colour until about a day after kick-off (the window is kick-off + an estimated match length + 24 h), so an evening game is still there the next morning. The panel opens on it with its full stats. **Right-click the result to dismiss it** when you have seen enough.
- **Live tab** — score with logos, FlashScore-style stats per sport (soccer: possession, shots, corners, cards; basketball: field goals, rebounds, assists, turnovers; hockey: shots, power play, faceoffs), scoring timeline, and textual play-by-play in English, as provided by ESPN. Lineups follow the sport: **11 starters per side** in soccer, the **starting five with their points** in basketball, and five of that side's forwards in hockey, in the order ESPN lists them (it marks no starters there). Works the same for a finished match.
- **Upcoming tab** — only your favorites' matches (3 days ahead), plus a **Results** section limited to the finals still inside the window above and not dismissed. With no favorite teams set, the favorites filter is off, so every match in the configured leagues is eligible; the Live, Upcoming and Results lists each show the first ten.
- **News tab** — league news for the competitions your teams appear in; Serie A is used when none of your favorites resolves to a league among the ones you configured — the usual case for the ESPN ids added from the Teams tab — and none of their matches is in the current boards. Click to open.
- **Teams tab** — **search as you type** (2+ letters) across every configured league, with logo: press ＋ to follow, ✕ to remove, then Save. National teams are included (search "italia"); the search matches team names and their short tokens, while free words (e.g. `como`) and raw ESPN ids are accepted in the `favoriteTeams` setting.
- **Open on FlashScore** (opens the FlashScore site) and **Gamecast ESPN** (opens the exact match) buttons for full details.

## Install

```bash
omarchy plugin add https://github.com/meviusisback/omarchy-live-scores
omarchy bar put meviusisback.live-scores --section left
```

Or clone by hand into `~/.config/omarchy/plugins/meviusisback.live-scores`, then rescan **and place it on the bar** — a rescan alone only registers the plugin, it does not enable it:

```bash
omarchy-shell shell rescanPlugins
omarchy bar put meviusisback.live-scores --section left
```

## Usage

- Click the bar icon to open the panel: keys `1–4` switch tabs, `R` refreshes.
- Right-click the icon to refresh immediately while a match is live; right-click a finished result to dismiss it — it stops showing on the bar and in the Results list. The widget remembers the last 20 dismissals (an older one can come back after 20 further dismissals); clearing `dismissedResults` brings them back.
- To follow a team: open the **Teams** tab, type 2+ letters, press ＋ on the team, then **Save**.

## Requirements

- Omarchy with the Quickshell shell
- `python3` (standard library only, nothing to install)
- Internet access (ESPN API + team logos)

## Configuration

Your favorite teams are edited in the panel's Teams tab; every setting is stored in the widget's `shell.json` entry, where the rest can also be edited:

| Key | Example |
|---|---|
| `favoriteTeams` | `inter,milan,juventus,napoli,roma` (or ESPN ids: `103,118`) |
| `leagues` | `soccer/ita.1,soccer/eng.1,…,basketball/nba,hockey/nhl` |
| `refreshIntervalSec` | `90` (30–600) |
| `goalBumpEnabled` | `true` — the goal animation: the score leans in and takes the accent on a goal. `false` keeps the accent and drops the movement |
| `dismissedResults` | ESPN event ids you dismissed with a right click, e.g. `401875019`; the widget keeps the last 20, clear it to show them again (an evicted one can reappear) |

Search covers every team in the leagues above: all of Serie A, 30 NBA, 32 NHL, national teams and more.

## How it works

A stdlib-only fetcher (`fetch_scores.py`) polls the ESPN public API (`site.api.espn.com`, **no key needed**) covering soccer (Serie A, Premier League, LaLiga, Bundesliga, Ligue 1, Eredivisie, Liga Portugal, Champions League, Europa League, Euros, Nations League with national teams), basketball (NBA) and hockey (NHL) — but not the lower divisions, which is the gap vs the full FlashScore database. Competition coverage is limited to those leagues: the plugin only accepts the slugs it ships, so a competition outside that list (the EuroCup, domestic basketball leagues other than the NBA, the lower divisions, the World Cup) is not covered at all — supporting one takes a code change. EuroLeague and the Italian LBA (`basketball/euroleague`, `basketball/lba`) were listed until 1.5.0 and have been removed: ESPN stopped publishing their scoreboards (empty for every date, standings and team web pages 404, though the teams API still returns the club list), so the widget showed nothing for a team you could pick in the Teams tab. A saved setting that names only those removed leagues falls back to the full league list; in a mixed setting they are silently dropped. The "FlashScore-style stats" are the official match data presented the FlashScore way; the panel's **Open on FlashScore** button opens the FlashScore site (`flashscore.it`) — the ESPN button opens the exact match. `Panel.qml` renders bar and panel from the fetched JSON.

Both provider and logo responses are read in chunks under a hard byte cap and one absolute deadline, with every redirect hop validated against an exact-host allowlist (HTTPS, no userinfo, port 443 only). A wall-clock watchdog shuts the socket down at the deadline, which also bounds a chunked-body drip that CPython reads through `readline()`, and DNS/connect run inside the same deadline instead of the socket timeout alone. Logos are proxied: `fetch_scores.py --logo` fetches the image through that validation and writes a `0600` cache file under `$XDG_CACHE_HOME/omarchy-live-scores/logos/`, and QML reads only the local file — it never fetches a remote image or follows a redirect. Every cache level from the plugin root down is verified as a real, private directory and held by descriptor before a chmod or prune touches its contents; a symlink or a level owned by another user is refused. The cache is `0700`, sha256-named and pruned when the panel opens. The board poll keeps the bar live while the panel is closed; summary and teams fetches start only while it is open, and their completions are ignored after close. The helper caps its own stdout at 1 MiB and QML keeps a post-hoc byte check; there is no unfireable live-byte guard in the shell.

Verify with `cd tests && python3 -m unittest discover -s . -p 'test_*.py'` — 154 tests, fixtures only, no network (the QML harnesses skip when `quickshell` is absent). Probe the fetcher directly:

```bash
python3 fetch_scores.py --favorites "inter,milan" --leagues "soccer/ita.1" | head -c 600
python3 fetch_scores.py --teams | head -c 300
```

## Removal

```bash
omarchy plugin remove meviusisback.live-scores --yes
```

That is the only command needed: it disables the widget (`setPluginEnabled … false`), deletes `~/.config/omarchy/plugins/meviusisback.live-scores` (a copy installed without `.git` is moved aside to a hidden `.<id>.bak.<timestamp>` directory instead) and then rescans the shell. Removing the plugin also removes its bar-layout entry, so the settings stored there — favorites, leagues, dismissed results — go with it: copy that entry out of `shell.json` first if you want to restore them later. (If the shell is not running, the command fails before deleting anything, so the plugin and its settings are left untouched: start the shell and re-run.)

## License

MIT — see [LICENSE](LICENSE).
