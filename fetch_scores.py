#!/usr/bin/env python3
"""Live scores for the Omarchy bar.

Reads league tables from ESPN's public API (site.api.espn.com, no key needed)
and prints JSON with:
  live      live matches of the favorite teams
  upcoming  upcoming matches of the favorites
  results   today's results of the favorites (finished)
  news      news from the favorites' leagues

Usage:
  fetch_scores.py --favorites "inter,juventus" --leagues "soccer/ita.1,..."
  fetch_scores.py --summary soccer/ita.1 401875036  # FlashScore-style stats
  fetch_scores.py --teams                            # searchable team catalog
"""

import argparse
import concurrent.futures as futures
import datetime as dt
import hashlib
import json
import os
import re
import socket
import stat
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

API = "https://site.api.espn.com/apis/site/v2/sports"
REQ_TIMEOUT = 12

# --------------------------------------------------------------- fetch guards
# Every ESPN response is read in chunks and stopped at a hard byte cap, under
# one wall-clock deadline that covers retries, redirects and parsing. The
# provider API and the image CDN have separate host allowlists: a redirect may
# only stay inside the list it started in, and plain http is never accepted.
API_HOSTS = frozenset({"site.api.espn.com"})
# ESPN serves every team logo from its image CDN. Exact host match: a suffix
# rule would also accept "evil-espncdn.com", so no suffix is used.
LOGO_HOSTS = frozenset({"a.espncdn.com"})
MAX_REDIRECTS = 3
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_LOGO_BYTES = 2 * 1024 * 1024
# The helper's stdout is parsed by QML in one piece: cap it too, so no hostile
# or broken payload can make the shell accumulate an unbounded string.
MAX_OUTPUT_BYTES = 1024 * 1024
FETCH_DEADLINE = 20.0
READ_CHUNK = 65536
USER_AGENT = "omarchy-live-scores/1.6.4"


class FetchError(Exception):
    """A bounded fetch failed in a way the UI can explain."""


class ResponseTooLarge(FetchError):
    """The response crossed the byte cap; it was never fully buffered."""


class FetchDeadline(FetchError):
    """The total fetch+parse deadline expired."""


class BlockedURL(FetchError):
    """A URL or a redirect left the approved scheme/host allowlist."""


def url_host(url):
    """Lowercase hostname of a URL, or "" when it cannot be parsed."""
    try:
        return (urllib.parse.urlsplit(str(url)).hostname or "").lower()
    except Exception:
        return ""


def url_is_allowed(url, allowed_hosts):
    """True only for https on an exact allowlisted host and the default port."""
    try:
        parts = urllib.parse.urlsplit(str(url))
        if parts.scheme.lower() != "https":
            return False
        if parts.username or parts.password:
            return False
        if parts.port not in (None, 443):
            return False
    except Exception:
        return False
    return (parts.hostname or "").lower() in allowed_hosts


def validate_url(url, allowed_hosts, what="url"):
    """Return url, or raise BlockedURL with a user-readable reason."""
    if not url_is_allowed(url, allowed_hosts):
        host = url_host(url) or "?"
        reason = "non-https" if not str(url).lower().startswith("https://") else host
        raise BlockedURL("refused {}: {}".format(what, str(reason)[:80]))
    return url


# The redirect policy belongs to the opener that actually follows redirects.
# `_open_with_deadline` builds that opener inside its worker thread, so the
# allowlist, the absolute deadline and the hop counter are instance state of
# the worker's handler. A thread-local set by the caller would not cross into
# the thread doing the fetch, and the worker would silently fall back to the
# API allowlist without a deadline or a hop budget.
class _RedirectPolicy:
    """Per-fetch redirect rules, owned by the worker's opener."""

    def __init__(self, hosts, deadline_at, max_hops=MAX_REDIRECTS):
        self.hosts = frozenset(hosts)
        self.deadline_at = deadline_at
        self.max_hops = int(max_hops)
        self.hops = 0
        self._lock = threading.Lock()

    def approve(self, newurl):
        """Validate and count one hop, or raise a FetchError subclass."""
        validate_url(newurl, self.hosts, "redirect")
        if (self.deadline_at is not None
                and time.monotonic() > self.deadline_at):
            raise FetchDeadline("redirect deadline exceeded")
        with self._lock:
            self.hops += 1
            hops = self.hops
        if hops > self.max_hops:
            raise BlockedURL(
                "too many redirects (limit {})".format(self.max_hops))


class _AllowlistRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse any redirect that leaves the policy's approved host set."""

    def __init__(self, policy):
        super().__init__()
        self.policy = policy

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.policy.approve(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _worker_redirect_handler(opener):
    """The policy handler installed on the opener a worker actually uses."""
    for handler in getattr(opener, "handlers", ()):
        if isinstance(handler, _AllowlistRedirectHandler):
            return handler
    raise FetchError("worker opener is missing the redirect policy")


def _assert_worker_policy(opener, policy):
    """Assert, inside the fetching worker, that its opener owns the policy."""
    handler = _worker_redirect_handler(opener)
    if handler.policy is not policy:
        raise FetchError("worker opener uses a different redirect policy")
    if not policy.hosts:
        raise FetchError("worker redirect policy has no host allowlist")
    if policy.deadline_at is None:
        raise FetchError("worker redirect policy has no deadline")
    return handler


def _open_url(request, timeout, opener):
    """The worker's network entry point; tests replace this seam."""
    return opener.open(request, timeout=timeout)


def _read_some(response, size, deadline_at):
    """One incremental read: read1 returns as soon as any bytes arrive.

    A plain read(n) blocks until n bytes or EOF, so a server dripping a byte
    every few seconds kept the read alive past the total deadline. read1 lets
    read_capped check the deadline between individual chunks; the socket
    timeout is additionally clamped to one second (or the deadline, if less)
    so a silent socket cannot sit in a read either. Fall back to read(n) for
    response stubs without read1.
    """
    try:
        remaining = deadline_at - time.monotonic()
        sock = response.fp.raw._sock
        sock.settimeout(max(0.05, min(1.0, remaining)))
    except Exception:
        pass
    read1 = getattr(response, "read1", None)
    if callable(read1):
        return read1(size)
    return response.read(size)


def _socket_for(response):
    """Best-effort access to the socket behind an HTTPResponse."""
    for path in (("fp", "raw", "_sock"), ("_fp", "fp", "raw", "_sock")):
        obj = response
        try:
            for attr in path:
                obj = getattr(obj, attr)
            return obj
        except Exception:
            continue
    return None


def _arm_watchdog(response, deadline_at):
    """Shut the socket down at deadline_at, even inside a chunked read.

    `read1` is incremental for ordinary bodies, but for
    `Transfer-Encoding: chunked` CPython reads the chunk-size line with
    `fp.readline()`; a drip keeps each individual socket read under an idle
    timeout and never returns to the loop that checks the deadline. The
    watchdog is the wall clock: at the deadline it shuts the socket down, the
    blocked read raises, and read_capped reports FetchDeadline.
    """
    sock = _socket_for(response)
    state = {"fired": False}

    def trip():
        state["fired"] = True
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass
            return
        # Response stubs without a reachable socket: closing the response is
        # the best available way to break a read still blocked in it.
        try:
            response.close()
        except Exception:
            pass

    timer = threading.Timer(max(0.0, deadline_at - time.monotonic()), trip)
    timer.daemon = True
    timer.start()
    return timer, state


def read_capped(response, max_bytes, deadline_at, what="response"):
    """Read response in chunks, stopping at max_bytes without buffering more."""
    watchdog, state = _arm_watchdog(response, deadline_at)
    try:
        buf = bytearray()
        while True:
            if time.monotonic() > deadline_at:
                raise FetchDeadline("{} deadline exceeded".format(what))
            remaining = max_bytes - len(buf)
            # Ask for at most one byte past the cap: enough to detect it,
            # never enough to read the rest of a hostile body.
            try:
                chunk = _read_some(response, min(READ_CHUNK, remaining + 1),
                                   deadline_at)
            except socket.timeout:
                raise FetchDeadline("{} deadline exceeded".format(what))
            except Exception:
                if (state and state["fired"]) or time.monotonic() >= deadline_at:
                    raise FetchDeadline("{} deadline exceeded".format(what))
                raise
            if not chunk:
                break
            if time.monotonic() > deadline_at:
                raise FetchDeadline("{} deadline exceeded".format(what))
            if not isinstance(chunk, (bytes, bytearray)):
                chunk = str(chunk).encode("utf-8", "replace")
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ResponseTooLarge(
                    "{} too large (limit {} bytes)".format(what, max_bytes))
        if time.monotonic() > deadline_at:
            raise FetchDeadline("{} deadline exceeded".format(what))
        return bytes(buf)
    finally:
        if watchdog is not None:
            watchdog.cancel()


def _open_with_deadline(request, deadline_at, policy=None):
    """Open a URL under the wall-clock deadline, DNS and connect included.

    `open(..., timeout=...)` bounds socket operations, but a stalled
    getaddrinfo/connect runs outside it. The call therefore runs in a daemon
    thread and is joined only until the deadline; a response that arrives
    after we gave up is closed instead of leaking. The redirect policy is
    installed on an opener built by that thread, so the host allowlist, the
    deadline and the hop limit are enforced where redirects are followed.
    """
    remaining = deadline_at - time.monotonic()
    if remaining <= 0:
        raise FetchDeadline("fetch deadline exceeded")
    if policy is None:
        policy = _RedirectPolicy(API_HOSTS, deadline_at)
    result = {}
    cancel = threading.Event()

    def worker():
        try:
            opener = urllib.request.build_opener(
                _AllowlistRedirectHandler(policy))
            _assert_worker_policy(opener, policy)
            resp = _open_url(
                request, timeout=min(REQ_TIMEOUT, remaining), opener=opener)
            if cancel.is_set():
                resp.close()
            else:
                result["resp"] = resp
        except Exception as exc:
            result["error"] = exc

    thread = threading.Thread(target=worker, daemon=True,
                              name="live-scores-open")
    thread.start()
    thread.join(remaining)
    if thread.is_alive():
        cancel.set()
        late = result.pop("resp", None)
        if late is not None:
            try:
                late.close()
            except Exception:
                pass
        raise FetchDeadline("fetch deadline exceeded")
    if time.monotonic() > deadline_at:
        resp = result.pop("resp", None)
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        raise FetchDeadline("fetch deadline exceeded")
    if "error" in result:
        raise result["error"]
    resp = result.get("resp")
    if resp is None:
        raise FetchError("fetch failed: no response")
    return resp


def _http_get(url, allowed_hosts=None, max_bytes=None, tries=1, deadline=None):
    """GET an allowlisted https URL under a byte cap and one total deadline."""
    hosts = API_HOSTS if allowed_hosts is None else frozenset(allowed_hosts)
    cap = MAX_RESPONSE_BYTES if max_bytes is None else int(max_bytes)
    attempts = max(1, int(tries))
    # `deadline` is an absolute time.monotonic() value; tests inject one.
    deadline_at = time.monotonic() + FETCH_DEADLINE if deadline is None else deadline
    validate_url(url, hosts, "request")
    last = None
    for attempt in range(attempts):
        remaining = deadline_at - time.monotonic()
        if remaining <= 0:
            raise FetchDeadline("fetch deadline exceeded")
        policy = _RedirectPolicy(hosts, deadline_at)
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": USER_AGENT})
            resp = _open_with_deadline(request, deadline_at, policy)
            try:
                return read_capped(resp, cap, deadline_at, "response")
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
        except FetchError:
            # A guard fired: retrying cannot make an oversized body smaller or
            # a refused redirect approved, so fail with the clean reason.
            raise
        except Exception as exc:
            last = exc
            if deadline_at - time.monotonic() <= 0:
                raise FetchDeadline("fetch deadline exceeded")
            if attempt + 1 < attempts:
                pause = min(1 + attempt, max(0.0, deadline_at - time.monotonic()))
                if pause > 0:
                    time.sleep(pause)
    raise last

LEAGUES = {
    "soccer/ita.1": "Serie A",
    "soccer/eng.1": "Premier League",
    "soccer/esp.1": "LaLiga",
    "soccer/ger.1": "Bundesliga",
    "soccer/fra.1": "Ligue 1",
    "soccer/uefa.champions": "Champions League",
    "soccer/uefa.europa": "Europa League",
    "soccer/uefa.euro": "Euros",
    "soccer/uefa.nations": "Nations League",
    "soccer/ned.1": "Eredivisie",
    "soccer/por.1": "Liga Portugal",
    "basketball/nba": "NBA",
    "hockey/nhl": "NHL",
}

# Leagues ESPN used to serve and no longer does: their scoreboard endpoint
# answers with an empty events list for every date, their standings and team
# schedules are 404, and espn.com/euroleague itself is gone (checked on
# 2026-12-01 against 62 days of the current season plus 2025 and 2024). They
# stay listed here only so a saved setting that still names them can be
# migrated instead of silently disabling the bar widget.
RETIRED_LEAGUES = {
    "basketball/euroleague": "EuroLeague",
    "basketball/lba": "LBA Serie A",
}

# ESPN uses /sports/<sport>/<league>: old values without sport
# (e.g. "ita.1") count as soccer so saved settings keep working.
def normalize_league(raw):
    raw = str(raw or "").strip()
    if "/" in raw:
        return raw if raw in LEAGUES else ""
    for key in LEAGUES:
        if key == "soccer/" + raw:
            return key
    return ""


def league_names(raw_list):
    out = []
    for item in str(raw_list or "").replace(";", ",").split(","):
        norm = normalize_league(item)
        if norm and norm not in out:
            out.append(norm)
    return out


def valid_leagues_or_empty(raw_list):
    """Empty setting = all leagues (default). Written-but-invalid = [].

    The exception is a stale setting that named only retired leagues: the user
    picked real competitions, ESPN dropped them, and returning [] would switch
    the widget off with nothing to explain it. Fall back to the full list.
    """
    if str(raw_list or "").strip() == "":
        return list(LEAGUES)
    names = league_names(raw_list)
    if not names and retired_leagues_in(raw_list):
        return list(LEAGUES)
    return names


def retired_leagues_in(raw_list):
    """Slugs of leagues the user still has saved that ESPN stopped serving."""
    out = []
    for item in str(raw_list or "").replace(";", ",").split(","):
        slug = item.strip()
        if slug in RETIRED_LEAGUES and slug not in out:
            out.append(slug)
    return out

# Italian aliases for national teams (ESPN names them in English).
NATIONAL_ALIASES = {
    "italy": ["italia"],
    "france": ["francia"],
    "spain": ["spagna"],
    "germany": ["germania"],
    "england": ["inghilterra"],
    "portugal": ["portogallo"],
    "netherlands": ["olanda", "paesi bassi"],
    "belgium": ["belgio"],
    "croatia": ["croazia"],
    "serbia": ["serbia"],
    "switzerland": ["svizzera"],
    "austria": ["austria"],
    "poland": ["polonia"],
    "denmark": ["danimarca"],
    "sweden": ["svezia"],
    "norway": ["norvegia"],
    "greece": ["grecia"],
    "turkey": ["turchia"],
    "ukraine": ["ucraina"],
    "scotland": ["scozia"],
    "wales": ["galles"],
    "romania": ["romania"],
}


def team_tokens(team):
    tokens = {fold(team.get("displayName", "")),
              fold(team.get("abbreviation", "")),
              fold(team.get("shortDisplayName", "")),
              fold(team.get("slug", "")).replace("-", " "),
              fold(team.get("location", "")),
              fold(team.get("name", ""))}
    for tok in list(tokens):
        tokens.update(NATIONAL_ALIASES.get(tok, []))
    return sorted(t for t in tokens if t)
TEAMS = [
    {"id": "inter", "label": "Inter", "league": "soccer/ita.1",
     "tokens": ["inter", "internazionale", "int"]},
    {"id": "milan", "label": "Milan", "league": "soccer/ita.1",
     "tokens": ["milan", "ac milan", "mil"]},
    {"id": "juventus", "label": "Juventus", "league": "soccer/ita.1",
     "tokens": ["juventus", "juve", "juv"]},
    {"id": "napoli", "label": "Napoli", "league": "soccer/ita.1",
     "tokens": ["napoli", "nap"]},
    {"id": "roma", "label": "Roma", "league": "soccer/ita.1",
     "tokens": ["roma", "as roma", "rom"]},
    {"id": "lazio", "label": "Lazio", "league": "soccer/ita.1",
     "tokens": ["lazio", "laz"]},
    {"id": "fiorentina", "label": "Fiorentina", "league": "soccer/ita.1",
     "tokens": ["fiorentina", "fio"]},
    {"id": "atalanta", "label": "Atalanta", "league": "soccer/ita.1",
     "tokens": ["atalanta", "ata"]},
    {"id": "bologna", "label": "Bologna", "league": "soccer/ita.1",
     "tokens": ["bologna", "bol"]},
    {"id": "torino", "label": "Torino", "league": "soccer/ita.1",
     "tokens": ["torino", "tor"]},
    {"id": "arsenal", "label": "Arsenal", "league": "soccer/eng.1",
     "tokens": ["arsenal", "ars"]},
    {"id": "liverpool", "label": "Liverpool", "league": "soccer/eng.1",
     "tokens": ["liverpool", "liv"]},
    {"id": "man-city", "label": "Man City", "league": "soccer/eng.1",
     "tokens": ["manchester city", "man city", "city", "mci"]},
    {"id": "chelsea", "label": "Chelsea", "league": "soccer/eng.1",
     "tokens": ["chelsea", "che"]},
    {"id": "man-utd", "label": "Man Utd", "league": "soccer/eng.1",
     "tokens": ["manchester united", "man utd", "manchester utd",
                "united", "mun"]},
    {"id": "tottenham", "label": "Tottenham", "league": "soccer/eng.1",
     "tokens": ["tottenham", "spurs", "tot"]},
    {"id": "real-madrid", "label": "Real Madrid", "league": "soccer/esp.1",
     "tokens": ["real madrid", "real", "rma"]},
    {"id": "barcellona", "label": "Barcelona", "league": "soccer/esp.1",
     "tokens": ["barcelona", "barcellona", "barca", "bar"]},
    {"id": "atletico", "label": "Atletico Madrid", "league": "soccer/esp.1",
     "tokens": ["atletico madrid", "atletico", "atl"]},
    {"id": "bayern", "label": "Bayern", "league": "soccer/ger.1",
     "tokens": ["bayern", "bayern monaco", "bay", "fc bayern"]},
    {"id": "dortmund", "label": "Dortmund", "league": "soccer/ger.1",
     "tokens": ["dortmund", "borussia dortmund", "bvb", "dor"]},
    {"id": "leverkusen", "label": "Leverkusen", "league": "soccer/ger.1",
     "tokens": ["leverkusen", "bayer", "lev", "bayer leverkusen"]},
    {"id": "psg", "label": "PSG", "league": "soccer/fra.1",
     "tokens": ["psg", "paris", "parigi", "paris saint-germain"]},
    {"id": "marsiglia", "label": "Marseille", "league": "soccer/fra.1",
     "tokens": ["marsiglia", "marseille", "om"]},
]

# ESPN stats -> FlashScore-style rows (label, ESPN key), per sport. Soccer,
# basketball and hockey expose completely different keys: using the soccer
# table everywhere is why basketball panels came out empty.
STAT_ROWS_BY_SPORT = {
    "soccer": [
        ("Possession %", "possessionPct"),
        ("Total shots", "totalShots"),
        ("Shots on target", "shotsOnTarget"),
        ("Corners", "wonCorners"),
        ("Fouls", "foulsCommitted"),
        ("Offside", "offsides"),
        ("Saves", "saves"),
        ("Yellow cards", "yellowCards"),
        ("Red cards", "redCards"),
    ],
    "basketball": [
        ("Field goals", "fieldGoalsMade-fieldGoalsAttempted"),
        ("3-pointers", "threePointFieldGoalsMade-threePointFieldGoalsAttempted"),
        ("Free throws", "freeThrowsMade-freeThrowsAttempted"),
        ("Rebounds", "totalRebounds"),
        ("Assists", "assists"),
        ("Steals", "steals"),
        ("Blocks", "blocks"),
        ("Turnovers", "turnovers"),
        ("Fouls", "fouls"),
        ("Points in paint", "pointsInPaint"),
    ],
    "hockey": [
        ("Shots", "shotsTotal"),
        ("Power play goals", "powerPlayGoals"),
        ("Power play chances", "powerPlayOpportunities"),
        ("Faceoff %", "faceoffPercent"),
        ("Hits", "hits"),
        ("Blocked shots", "blockedShots"),
        ("Takeaways", "takeaways"),
        ("Giveaways", "giveaways"),
        ("Penalty minutes", "penaltyMinutes"),
    ],
}

# A finished match stays on screen for the rest of the day, so the window is a
# full day from kick-off: long enough to survive an evening game watched after
# midnight, short enough that last week's matchday never shows up.
RESULT_LINGER = dt.timedelta(hours=24)

# Rough length of a match, used only to decide whether a "post" event really
# just ended. Over-estimating is harmless; the linger window dominates.
SPORT_DURATION = {
    "soccer": dt.timedelta(hours=2),
    "basketball": dt.timedelta(hours=3),
    "hockey": dt.timedelta(hours=3),
}

# "45'+2'" -> base 45, added 2. Used to order live soccer matches.
REGULATION_PERIODS = {"basketball": 4, "hockey": 3}

# Scale for progress_key: "fraction of the match played" times this.
PERIOD_UNITS = 1000

SOCCER_CLOCK = re.compile(r"^\s*(\d+)\s*'(?:\s*\+\s*(\d+))?")

# "post" alone is not enough: ESPN marks postponed, canceled and suspended
# events as post too, and they must never be shown as a final result.
NOT_A_RESULT = {"postponed", "canceled", "cancelled", "suspended",
                "abandoned", "delayed"}


def sport_of(league):
    return str(league or "").split("/")[0]


def parse_iso(value):
    """ESPN date -> aware UTC datetime, or None when it is not parseable.

    Never raises: one malformed event must not empty the whole payload.
    """
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # "+0000" / "-0500" offsets without a colon.
    if len(text) > 5 and text[-5] in "+-" and text[-4:].isdigit() and text[-3] != ":":
        text = text[:-2] + ":" + text[-2:]
    try:
        stamp = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp.astimezone(dt.timezone.utc)


def is_finished(match):
    if match.get("state") != "post":
        return False
    detail = fold(match.get("detail", ""))
    return not any(word in detail for word in NOT_A_RESULT)


def finished_recently(match, now=None):
    """A final result worth keeping on screen.

    The window runs from kick-off: the match itself plus RESULT_LINGER, so a
    game that started 23 h ago is gone by tomorrow while an evening kick-off
    is still there the next morning.
    """
    if not is_finished(match):
        return False
    started = parse_iso(match.get("date"))
    if started is None:
        # An undated event can never age out, so it must not be kept: it
        # would pin an arbitrary match on the bar forever.
        return False
    now = now or dt.datetime.now(dt.timezone.utc)
    duration = SPORT_DURATION.get(sport_of(match.get("league")), dt.timedelta(hours=3))
    return started + duration + RESULT_LINGER >= now


def result_sort_key(match):
    started = parse_iso(match.get("date"))
    return started or dt.datetime.min.replace(tzinfo=dt.timezone.utc)


def period_number(match):
    """ESPN's period is normally an int, but it also ships floats (3.0) and a
    hostile payload can send anything: accept a whole number, never raise, or
    one bad field blanks the whole summary."""
    value = match.get("period")
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        # 3.0 is the third period; 3.5 or NaN is not a period at all.
        # Compare against the int directly: float(10**400) would overflow.
        try:
            whole = int(value)
        except (ValueError, OverflowError, TypeError):
            return 0
        if isinstance(value, float):
            if value != whole or not value == value:  # NaN, inf, fraction
                return 0
        return whole if whole > 0 else 0
    try:
        text = str(value).strip()
        return int(text) if text.isdigit() else 0
    except (TypeError, ValueError):
        return 0


def progress_key(match):
    """How far a live match has come, on one scale for every sport.

    The bar shows the most advanced live match, so a Q1 tip-off must not
    outrank a soccer match at 89'. Both become "fraction of the match played"
    scaled to PERIOD_UNITS, with the raw unit as a tiebreak inside a period.
    """
    sport = sport_of(match.get("league"))
    period = period_number(match)
    if sport == "soccer":
        # ESPN writes stoppage time as "45'+2'": taking every digit makes it
        # 452, which would outrank a second-half "67'".
        found = SOCCER_CLOCK.match(str(match.get("clock", "")))
        if not found:
            return 0
        base = int(found.group(1))
        added = int(found.group(2) or 0)
        played = min(1.0, (base + added) / 90.0)
        return int(played * PERIOD_UNITS) * 100 + min(added, 99)
    clock = str(match.get("clock", ""))
    minutes, _, seconds = clock.partition(":")
    try:
        remaining = int(minutes) * 60 + (int(seconds[:2]) if seconds[:2].isdigit() else 0)
    except ValueError:
        remaining = 0
    regulation = REGULATION_PERIODS.get(sport, 4)
    period_len = 60 * 60 if sport == "hockey" else 12 * 60
    # How far into the match: completed periods plus the current one.
    played_seconds = max(0, period - 1) * period_len + max(0, period_len - remaining)
    total_seconds = regulation * period_len
    played = min(1.0, played_seconds / total_seconds) if total_seconds else 0.0
    return int(played * PERIOD_UNITS) * 100 + period


def match_label(match):
    """Short status for the bar: "67'", "Q3 5:23", "P2 12:04", "FT", "Final"."""
    sport = sport_of(match.get("league"))
    if is_finished(match):
        return "FT" if sport == "soccer" else "Final"
    if match.get("state") == "pre":
        # Not started: the panel shows the date, not a 0-0 clock.
        return str(match.get("detail", "")) or "Scheduled"
    period = period_number(match)
    clock = str(match.get("clock", "")).strip()
    regulation = REGULATION_PERIODS.get(sport, 0)
    if sport == "basketball":
        if regulation and period > regulation:
            over = "OT" if period == regulation + 1 else "OT{}".format(period - regulation)
            return "{} {}".format(over, clock).strip()
        if not period:
            return clock or "live"
        return "Q{} {}".format(period, clock).strip() if clock else "Q{}".format(period)
    if sport == "hockey":
        if regulation and period > regulation:
            over = "OT" if period == regulation + 1 else "OT{}".format(period - regulation)
            return "{} {}".format(over, clock).strip()
        if not period:
            return clock or "live"
        return "P{} {}".format(period, clock).strip() if clock else "P{}".format(period)
    if clock:
        return clock
    detail = str(match.get("detail", ""))
    return detail or "live"


def fold(text):
    """Lowercase without accents, so 'atletico' matches 'atlético'."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def http_get_json(url, tries=3):
    deadline_at = time.monotonic() + FETCH_DEADLINE
    raw = _http_get(url, allowed_hosts=API_HOSTS,
                    max_bytes=MAX_RESPONSE_BYTES, tries=tries,
                    deadline=deadline_at)
    # The deadline covers parsing too: a body that fit the byte cap but left
    # no time to parse must fail visibly instead of running past the budget.
    if time.monotonic() > deadline_at:
        raise FetchDeadline("parse deadline exceeded")
    data = json.loads(raw.decode("utf-8", "replace"))
    if time.monotonic() > deadline_at:
        raise FetchDeadline("parse deadline exceeded")
    return data


def http_get_bytes(url, allowed_hosts=None, max_bytes=None, tries=1):
    """GET image bytes from an allowlisted https host, redirects included."""
    hosts = LOGO_HOSTS if allowed_hosts is None else allowed_hosts
    cap = MAX_LOGO_BYTES if max_bytes is None else max_bytes
    return _http_get(url, allowed_hosts=hosts, max_bytes=cap, tries=tries)


def approved_logo(url, allowed_hosts=None):
    """The URL only when it points at the approved image CDN, else ""."""
    hosts = LOGO_HOSTS if allowed_hosts is None else allowed_hosts
    if not isinstance(url, str):
        return ""
    return url if url_is_allowed(url, hosts) else ""


CACHE_DIR_MODE = 0o700
CACHE_FILE_MODE = 0o600


class CacheDirRefused(FetchError):
    """The cache directory is not the one the plugin verified and holds."""


def plugin_cache_root():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "omarchy-live-scores")


def logo_cache_dir():
    return os.path.join(plugin_cache_root(), "logos")


def logo_cache_path(url):
    digest = hashlib.sha256(str(url).encode("utf-8")).hexdigest()
    return os.path.join(logo_cache_dir(), digest + ".img")


class _HeldCacheDir:
    """A verified cache level pinned by descriptor.

    Every destructive operation is performed through the descriptor of the
    level being operated on (`fchmod`, `unlink(..., dir_fd=...)`); the
    descriptor is re-checked against the path before and after each step, so
    a directory swapped for a symlink is refused instead of redirecting the
    operation elsewhere. A held level also holds its parent, so a swap above
    the directory being operated on is refused too.
    """

    def __init__(self, fd, path, dev, ino, parent=None):
        self.fd = fd
        self.path = path
        self.dev = dev
        self.ino = ino
        self.parent = parent

    def verify(self):
        if self.parent is not None:
            self.parent.verify()
        try:
            held = os.fstat(self.fd)
        except OSError as exc:
            raise CacheDirRefused(
                "refusing cache operation: handle is gone ({})".format(exc))
        if (not stat.S_ISDIR(held.st_mode)
                or (held.st_dev, held.st_ino) != (self.dev, self.ino)):
            raise CacheDirRefused(
                "refusing cache operation: held directory is not the "
                "verified one")
        try:
            current = os.lstat(self.path)
        except OSError as exc:
            raise CacheDirRefused(
                "refusing cache operation: cache directory moved ({})"
                .format(exc))
        if (stat.S_ISLNK(current.st_mode)
                or not stat.S_ISDIR(current.st_mode)
                or (current.st_dev, current.st_ino) != (self.dev, self.ino)):
            raise CacheDirRefused(
                "refusing cache operation: cache directory was replaced")

    def chmod_private(self):
        self.verify()
        level = self
        while level is not None:
            os.fchmod(level.fd, CACHE_DIR_MODE)
            level = level.parent
        # If a path was swapped while the chmods ran, say so even though
        # every change landed on the held directory and nowhere else.
        self.verify()

    def stat(self, name):
        self.verify()
        return os.stat(name, dir_fd=self.fd, follow_symlinks=False)

    def listdir(self):
        self.verify()
        return os.listdir(self.fd)

    def open_new(self, name, mode):
        self.verify()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        return os.open(name, flags, mode, dir_fd=self.fd)

    def replace(self, src, dst):
        self.verify()
        os.replace(src, dst, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        self.verify()

    def unlink(self, name):
        self.verify()
        os.unlink(name, dir_fd=self.fd)
        self.verify()

    def close(self):
        parent, self.parent = self.parent, None
        if self.fd is not None:
            fd, self.fd = self.fd, None
            try:
                os.close(fd)
            except OSError:
                pass
        if parent is not None:
            parent.close()


def _cache_level_paths(directory):
    """Every cache level from the plugin root down to `directory`.

    The real layout has the plugin root under the user cache dir and the
    logos directory inside it, but any deeper run directory is included too.
    A caller pointing at an alternate tree still gets its level verified
    together with the directory that owns it.
    """
    path = os.path.abspath(directory)
    root = os.path.abspath(plugin_cache_root())
    if path == root:
        return [root]
    if path.startswith(root + os.sep):
        parts = os.path.relpath(path, root).split(os.sep)
        levels = [root]
        for index in range(1, len(parts) + 1):
            levels.append(os.path.join(root, *parts[:index]))
        return levels
    return [os.path.dirname(path), path]


def _verify_level_info(path, info):
    """A cache level must be the real, private directory expected there."""
    if (stat.S_ISLNK(info.st_mode)
            or not stat.S_ISDIR(info.st_mode)):
        raise CacheDirRefused(
            "refusing cache level: {} is not a real directory".format(path))
    if info.st_uid != os.geteuid():
        raise CacheDirRefused(
            "refusing cache level: {} is not owned by the plugin user"
            .format(path))
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise CacheDirRefused(
            "refusing cache level: {} is group or other writable".format(path))


def _ensure_level(path, name, parent):
    """Create one level when absent, verify it, then hold it by descriptor."""
    if parent is None:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            try:
                os.mkdir(path, CACHE_DIR_MODE)
            except FileExistsError:
                pass
            except OSError as exc:
                raise CacheDirRefused(
                    "cache level cannot be created: {}".format(exc))
            try:
                info = os.lstat(path)
            except OSError as exc:
                raise CacheDirRefused(
                    "cache level cannot be inspected: {}".format(exc))
        except OSError as exc:
            raise CacheDirRefused(
                "cache level cannot be inspected: {}".format(exc))
    else:
        try:
            info = os.stat(name, dir_fd=parent.fd, follow_symlinks=False)
        except FileNotFoundError:
            try:
                os.mkdir(name, CACHE_DIR_MODE, dir_fd=parent.fd)
            except FileExistsError:
                pass
            except OSError as exc:
                raise CacheDirRefused(
                    "cache level cannot be created: {}".format(exc))
            try:
                info = os.stat(name, dir_fd=parent.fd,
                               follow_symlinks=False)
            except OSError as exc:
                raise CacheDirRefused(
                    "cache level cannot be inspected: {}".format(exc))
        except OSError as exc:
            raise CacheDirRefused(
                "cache level cannot be inspected: {}".format(exc))

    _verify_level_info(path, info)

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        if parent is None:
            fd = os.open(path, flags)
        else:
            fd = os.open(name, flags, dir_fd=parent.fd)
    except OSError as exc:
        raise CacheDirRefused(
            "refusing cache level: cannot hold {} ({})".format(path, exc))
    try:
        held = os.fstat(fd)
        if (not stat.S_ISDIR(held.st_mode)
                or (held.st_dev, held.st_ino) != (info.st_dev, info.st_ino)):
            raise CacheDirRefused(
                "refusing cache level: held directory is not the "
                "verified one")
    except Exception:
        os.close(fd)
        raise
    return _HeldCacheDir(fd, path, info.st_dev, info.st_ino, parent)


def _ensure_cache_dir(directory):
    """Create missing levels, then verify and pin every level in turn."""
    path = os.path.abspath(directory)
    levels = _cache_level_paths(path)
    try:
        os.makedirs(os.path.dirname(levels[0]), mode=CACHE_DIR_MODE,
                    exist_ok=True)
    except OSError as exc:
        raise CacheDirRefused(
            "cache root cannot be created: {}".format(exc))
    held = []
    try:
        parent = None
        for level in levels:
            parent = _ensure_level(level, os.path.basename(level), parent)
            held.append(parent)
    except Exception:
        for level in reversed(held):
            level.close()
        raise
    return held[-1]


def fetch_logo_to_cache(url, allowed_hosts=None, max_bytes=None):
    """Fetch an allowlisted logo through the validating redirect path.

    Qt's Image loader follows redirects itself, so the panel never hands it a
    remote URL: this writes the validated bytes to a cache file and QML reads
    only that local file. Reuses a regular cached file when one is present.
    The directory is pinned by descriptor before the chmod or any write.
    """
    hosts = LOGO_HOSTS if allowed_hosts is None else allowed_hosts
    cap = MAX_LOGO_BYTES if max_bytes is None else int(max_bytes)
    validate_url(url, hosts, "logo")
    directory = logo_cache_dir()
    name = hashlib.sha256(str(url).encode("utf-8")).hexdigest() + ".img"
    held = _ensure_cache_dir(directory)
    try:
        held.chmod_private()
        try:
            info = held.stat(name)
        except OSError:
            info = None
        if (info is not None and stat.S_ISREG(info.st_mode)
                and 0 < info.st_size <= cap):
            return os.path.join(directory, name)
        data = http_get_bytes(url, allowed_hosts=hosts, max_bytes=cap, tries=1)
        if not data:
            raise FetchError("empty logo response")
        fd = None
        tmp = ".logo-{}".format(os.urandom(8).hex())
        try:
            fd = held.open_new(tmp, CACHE_FILE_MODE)
            try:
                os.fchmod(fd, CACHE_FILE_MODE)
            except OSError:
                pass
            with os.fdopen(fd, "wb") as fh:
                fd = None
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            held.replace(tmp, name)
            tmp = ""
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if tmp:
                try:
                    os.unlink(tmp, dir_fd=held.fd)
                except OSError:
                    pass
    finally:
        held.close()
    return os.path.join(directory, name)


def logo_payload(url):
    """The one JSON document `--logo` prints for QML."""
    try:
        path = fetch_logo_to_cache(url)
        return {"url": str(url)[:2048], "path": path, "error": ""}
    except Exception as exc:
        return {"url": str(url)[:2048], "path": "",
                "error": str(exc)[:120] or "logo-failed"}


LOGO_FILENAME = re.compile(r"^[0-9a-f]{64}\.img$")


def prune_logo_cache(max_files=200, max_age_seconds=7 * 24 * 3600):
    """Keep the logo cache bounded. Called when the panel opens.

    Only our sha256-named regular files are touched; a symlink, a directory or
    any other name in the cache dir is left alone. The directory is pinned by
    descriptor and every unlink is relative to that descriptor.
    """
    directory = logo_cache_dir()
    removed = 0
    try:
        held = _ensure_cache_dir(directory)
    except FetchError as exc:
        return {"removed": 0, "error": str(exc)[:120]}
    try:
        held.chmod_private()
        names = held.listdir()
        now = time.time()
        entries = []
        for name in names:
            if not LOGO_FILENAME.match(name):
                continue
            try:
                info = held.stat(name)
            except CacheDirRefused:
                raise
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if now - info.st_mtime > max_age_seconds:
                try:
                    held.unlink(name)
                    removed += 1
                except CacheDirRefused:
                    raise
                except OSError:
                    pass
                continue
            entries.append((info.st_mtime, name))
        entries.sort()
        for _, name in (entries[:-max_files]
                        if len(entries) > max_files else []):
            try:
                held.unlink(name)
                removed += 1
            except CacheDirRefused:
                raise
            except OSError:
                pass
    except FetchError as exc:
        return {"removed": removed, "error": str(exc)[:120]}
    except OSError as exc:
        return {"removed": removed, "error": str(exc)[:120]}
    finally:
        held.close()
    return {"removed": removed, "error": ""}


def parse_favorites(raw):
    return [fold(p.strip()) for p in str(raw or "").replace(";", ",").split(",") if p.strip()]


def favorite_matchers(favorites):
    """One rule per favorite: (sport|None, ESPN id|None, keys).
    - numeric ids (from search): direct match, any sport;
    - catalog names: same sport only, whole words or exact abbreviation
      ("int" must not match "saint", "mil" must not match Milwaukee);
    - free words: whole words, any sport."""
    by_id = {t["id"]: t for t in TEAMS}
    out = []
    for fav in favorites:
        team = by_id.get(fav)
        if team:
            out.append((team["league"].split("/")[0], None, team["tokens"]))
        elif fav.isdigit():
            out.append((None, fav, []))
        else:
            out.append((None, None, [fav]))
    return out


def token_hit(token, name_words, abbr):
    if token and token == abbr:
        return True
    parts = token.split()
    return bool(parts) and all(p in name_words for p in parts)


def match_is_favorite(match, matchers):
    sport = match["league"].split("/")[0]
    for fav_sport, fid, tokens in matchers:
        if fid:
            if match["home"].get("id") == fid or match["away"].get("id") == fid:
                return True
            continue
        if fav_sport and fav_sport != sport:
            continue
        for side in ("home", "away"):
            info = match[side]
            words = set(fold(info["name"]).split())
            if any(token_hit(t, words, fold(info["abbr"])) for t in tokens):
                return True
    return False


def competitor_info(comp):
    team = comp.get("team", {})
    logos = team.get("logos") or []
    logo = team.get("logo", "") or (logos[0].get("href", "") if logos else "")
    return {
        "id": str(team.get("id", ""))[:32],
        "name": str(team.get("displayName", "?"))[:80],
        "abbr": str(team.get("abbreviation", "?"))[:16],
        "score": str(comp.get("score", "0"))[:12],
        "logo": approved_logo(logo),
        "winner": bool(comp.get("winner")),
    }


def espn_link(league, event_id):
    """Public ESPN page for one event.

    ESPN's URL shape depends on the sport: soccer pages live under
    ``/soccer/<match|report>``, while basketball and hockey pages are addressed
    by the LEAGUE slug directly (``/nba/game/...``, ``/nhl/game/...``) — the
    ``/basketball/...`` and ``/hockey/...`` prefixes return 404.
    """
    sport, _, slug = league.partition("/")
    kind = "match" if sport == "soccer" else "game"
    eid = "".join(c for c in str(event_id) if c in "0123456789") or "0"
    if sport == "soccer" or not slug:
        return "https://www.espn.com/soccer/{}/_/gameId/{}".format(kind, eid)
    return "https://www.espn.com/{}/{}/_/gameId/{}".format(slug, kind, eid)


def normalize_event(league, event):
    comp = (event.get("competitions") or [{}])[0]
    comps = comp.get("competitors", [])
    home = next((c for c in comps if c.get("homeAway") == "home"), comps[0] if comps else {})
    away = next((c for c in comps if c.get("homeAway") == "away"), comps[1] if len(comps) > 1 else {})
    status = event.get("status", {})
    stype = status.get("type", {})
    match = {
        # The id is the value Panel persists into shell.json when a result is
        # dismissed, and it becomes the value of a URL: digits only, bounded,
        # so a hostile id cannot bloat the settings file or smuggle list
        # separators into it.
        "id": "".join(c for c in str(event.get("id", ""))
                      if c in "0123456789")[:32],
        "league": league,
        "leagueName": str(LEAGUES.get(league, league))[:40],
        "home": competitor_info(home),
        "away": competitor_info(away),
        "state": stype.get("state", ""),  # in = live, pre, post = finished
        "detail": str(stype.get("shortDetail") or stype.get("detail") or "")[:60],
        "clock": status.get("displayClock", ""),
        "period": status.get("period", 0),
        "date": event.get("date", ""),
        "espnLink": espn_link(league, event.get("id", "")),
    }
    # Derived fields so the panel never has to know about sports: the bar
    # label ("67'", "Q3 5:23", "FT") and a numeric sort key.
    match["label"] = str(match_label(match))[:40]
    match["progress"] = progress_key(match)
    match["finished"] = is_finished(match)
    return match


def fetch_league_board(league, date=None, errors=None):
    url = "{}/{}/scoreboard".format(API, league)
    if date:
        url += "?dates=" + date
    try:
        data = http_get_json(url)
    except FetchError as exc:
        # A guard fired (byte cap, deadline, redirect). Keep the other leagues
        # and surface the reason in the payload so the bar is not silently
        # stale for the whole session.
        sys.stderr.write("live-scores: {} {}: {}\n".format(league, date or "", exc))
        if errors is not None:
            errors.append(str(exc))
        return league, []
    except Exception as exc:  # network down: that league is skipped, others stay
        sys.stderr.write("live-scores: {} {}: {}\n".format(league, date or "", exc))
        return league, []
    events = []
    for event in data.get("events", []):
        try:
            events.append(normalize_event(league, event))
        except Exception as exc:  # one broken event, not the whole league
            sys.stderr.write("live-scores: {} bad event: {}\n".format(league, exc))
    return league, events


def fetch_news(league, limit=6, errors=None):
    try:
        data = http_get_json("{}/{}/news?limit={}".format(API, league, limit))
        out = []
        for art in data.get("articles", [])[:limit]:
            links = art.get("links", {})
            web = links.get("web", {}) if isinstance(links, dict) else {}
            out.append({
                "headline": art.get("headline", ""),
                "description": (art.get("description", "") or "")[:180],
                "link": web.get("href", ""),
                "published": art.get("published", ""),
                "league": LEAGUES.get(league, league),
            })
        return out
    except FetchError as exc:
        sys.stderr.write("live-scores news {}: {}\n".format(league, exc))
        if errors is not None:
            errors.append(str(exc))
        return []
    except Exception as exc:
        sys.stderr.write("live-scores news {}: {}\n".format(league, exc))
        return []


def board_jobs(leagues, today=None):
    """(league, ESPN date or None) pairs to fetch.

    The plain board is ESPN's current matchday; the next three days keep
    "Upcoming" populated; yesterday keeps a match that ended after midnight
    findable, so its result does not vanish at 00:00.
    """
    today = today or dt.date.today()
    jobs = [(league, None) for league in leagues]
    for offset in (1, 2, 3, -1):
        day = (today + dt.timedelta(days=offset)).strftime("%Y%m%d")
        jobs.extend((league, day) for league in leagues)
    return jobs


def scoreboard_payload(favorites_raw, leagues_raw, now=None):
    """`now` is injectable so tests never depend on the wall clock."""
    now = now or dt.datetime.now(dt.timezone.utc)
    favorites = parse_favorites(favorites_raw)
    matchers = favorite_matchers(favorites)
    leagues = valid_leagues_or_empty(leagues_raw)
    if not leagues:
        return {"live": [], "liveTotal": 0, "upcoming": [], "results": [],
                "lastResult": None, "news": [], "error": "no-valid-leagues"}

    jobs = board_jobs(leagues)

    boards = {}
    guard_errors = []
    with futures.ThreadPoolExecutor(max_workers=min(6, len(jobs))) as pool:
        for league, matches in pool.map(
                lambda j: fetch_league_board(j[0], j[1], guard_errors), jobs):
            boards.setdefault(league, []).extend(matches)
    # Same match on several days: keep the first occurrence.
    for league in boards:
        seen, uniq = set(), []
        for match in boards[league]:
            if match["id"] not in seen:
                seen.add(match["id"])
                uniq.append(match)
        boards[league] = uniq

    live, upcoming, results = [], [], []
    for league in leagues:
        for match in boards.get(league, []):
            if favorites and not match_is_favorite(match, matchers):
                continue
            # One unparseable event must not take the whole board down.
            try:
                if match["state"] == "in":
                    live.append(match)
                elif match["state"] == "pre":
                    upcoming.append(match)
                elif finished_recently(match, now):
                    results.append(match)
            except Exception as exc:
                sys.stderr.write("live-scores: skip {}: {}\n".format(match.get("id"), exc))

    upcoming.sort(key=lambda m: result_sort_key(m))
    # Live first by progress (soccer minutes, then period + clock). Stable
    # sort, so within the same progress the board order is kept.
    live.sort(key=lambda m: m.get("progress", 0), reverse=True)
    # Newest final first, so the bar shows the match that just ended.
    # Newest first; ties on kick-off (20:45 games are the norm) break on the
    # id so "the last match" is stable between polls.
    results.sort(key=lambda m: (result_sort_key(m), m.get("id", "")), reverse=True)

    # News from the leagues involved (favorites playing or picked),
    # Serie A as fallback.
    fav_leagues = []
    for fav in favorites:
        team = next((t for t in TEAMS if t["id"] == fav), None)
        if team and team["league"] in leagues and team["league"] not in fav_leagues:
            fav_leagues.append(team["league"])
    for match in live + upcoming + results:
        if match["league"] not in fav_leagues:
            fav_leagues.append(match["league"])
    news = []
    for league in (fav_leagues or ["soccer/ita.1"]):
        news.extend(fetch_news(league, limit=5, errors=guard_errors))
    news = news[:10]

    return {"live": live[:10], "liveTotal": len(live), "upcoming": upcoming[:10],
            "results": results[:10],
            "lastResult": results[0] if results else None,
            "news": news,
            "error": guard_errors[0][:200] if guard_errors else ""}


def box(value):
    """A dict, or an empty one: the payload is untrusted at every level."""
    return value if isinstance(value, dict) else {}


def list_of(container, key):
    """container[key] as a list, or [] when it is missing or the wrong type."""
    value = box(container).get(key)
    return value if isinstance(value, list) else []


def summary_payload(league, event_id):
    league = normalize_league(league)
    event_id = "".join(c for c in str(event_id) if c.isdigit())
    if not league or not event_id:
        return {"match": {}, "stats": [], "timeline": [], "lineups": [],
                "commentary": [], "news": [], "error": "bad-summary-request"}
    data = http_get_json("{}/{}/summary?event={}".format(API, league, event_id))
    if not isinstance(data, dict):
        data = {}
    # Every container below is treated as untrusted: a payload where
    # `header` or a list inside it is not the expected type must degrade to
    # "no detail for that section", never take the whole summary down.
    header = box(data.get("header")).get("competitions") or [{}]
    header = box(header[0] if isinstance(header, list) and header else {})
    teams = [t for t in list_of(data.get("boxscore"), "teams")
             if isinstance(t, dict) and isinstance(t.get("homeAway"), str)]
    by_side = {t["homeAway"]: t for t in teams}
    sport = sport_of(league)

    def stats_for(side):
        return {s.get("name"): s.get("displayValue")
                for s in list_of(by_side.get(side) or {}, "statistics")
                if isinstance(s, dict)}

    # Only rows that really exist: soccer, basketball and hockey expose
    # different keys, so the table is picked per sport.
    home_raw = stats_for("home")
    away_raw = stats_for("away")
    stats = []
    for label, key in STAT_ROWS_BY_SPORT.get(sport, STAT_ROWS_BY_SPORT["soccer"]):
        home, away = home_raw.get(key), away_raw.get(key)
        if home is None and away is None:
            continue
        stats.append({"label": label, "home": home if home is not None else "–",
                      "away": away if away is not None else "–"})

    timeline = []
    for det in list_of(header, "details"):
        if not isinstance(det, dict):
            continue
        clock = box(det.get("clock")).get("displayValue", "")
        if det.get("scoringPlay"):
            kind, what = ("penalty" if det.get("penaltyKick") else "goal",
                          "Penalty goal" if det.get("penaltyKick") else "Goal")
        elif det.get("redCard"):
            kind, what = "card", "Red card"
        elif det.get("yellowCard"):
            kind, what = "card", "Yellow card"
        else:
            kind, what = "info", "Event"
        athletes = " · ".join(
            str(box(p.get("athlete")).get("displayName", ""))
            for p in list_of(det, "participants") if isinstance(p, dict))
        text = "{} {}".format(clock, what).strip()
        if athletes:
            text += " — " + athletes
        timeline.append({
            "clock": str(clock)[:30], "text": text[:300], "kind": kind,
            "team": str(box(det.get("team")).get("abbreviation", ""))[:16],
        })
    # Same bounds as the plays fallback: a match does not need more rows
    # than fit on screen, and one long string must not become a huge Text.
    timeline = timeline[-15:]

    plays = [p for p in list_of(data, "plays") if isinstance(p, dict)]
    # Basketball and hockey have no `details`: the scoring plays live in
    # `plays` (110 of 443 for one NBA game), so the soccer timeline came out
    # empty. Same shape, newest first, capped like the commentary.
    if not timeline and plays:
        for play in plays:
            if not play.get("scoringPlay"):
                continue
            period = box(play.get("period")).get("displayValue", "")
            clock = box(play.get("clock")).get("displayValue", "")
            text = str(play.get("text") or "").strip()
            if not text:
                continue
            timeline.append({
                "clock": "{} {}".format(period, clock)[:30].strip(),
                "text": text[:300],
                "kind": "score",
                "team": "",
                "score": "{}–{}".format(play.get("homeScore", ""), play.get("awayScore", ""))[:20],
            })
        timeline = timeline[-15:]

    # Formazioni: titolari per parte (numero, nome, ruolo). Soccer ships
    # `rosters`; basketball and hockey ship the starters in `boxscore.players`
    # instead, which is why the lineups section never appeared for them.
    # A match has at most two sides: the cap keeps a hostile payload from
    # instantiating thousands of groups in the panel.
    # Build first, truncate last: capping the raw list before the "skip
    # entries with no statistics" filter would let one empty entry take a
    # real team's place.
    lineups = []
    for entry in list_of(data, "rosters"):
        if not isinstance(entry, dict):
            continue
        side = entry.get("homeAway", "")
        roster = [p for p in list_of(entry, "roster") if isinstance(p, dict)]
        starters = [p for p in roster if p.get("starter")] or roster[:11]
        players = []
        for p in starters:
            athlete = box(p.get("athlete"))
            pos = box(p.get("position"))
            players.append({
                "num": str(p.get("jersey", "")),
                "name": athlete.get("shortName") or athlete.get("displayName", "?"),
                "pos": pos.get("abbreviation", ""),
            })
        if not players:
            # An empty roster must not consume one of the two slots and hide
            # the other side of the match.
            continue
        team = box(entry.get("team"))
        lineups.append({"side": str(side)[:16], "label": "Lineups",
                        "team": str(team.get("abbreviation", ""))[:16],
                        "players": players[:11]})
        if len(lineups) >= 2:
            break
    if not lineups:
        for entry in list_of(box(data.get("boxscore")), "players"):
            if not isinstance(entry, dict):
                continue
            stats_groups = [g for g in list_of(entry, "statistics") if isinstance(g, dict)]
            if not stats_groups:
                continue
            # Basketball has one group per team; hockey splits each team into
            # forwards / defenses / goalies, and the group carries its own
            # name. statistics[0] used to be taken for every team, which
            # labelled the SECOND TEAM's forwards as "Defence".
            groups = [g for g in stats_groups
                      if list_of(g, "athletes") or list_of(g, "keys")]
            if sport == "hockey":
                groups = [g for g in groups
                          if fold(g.get("name") or "").strip() == "forwards"] or groups
            if not groups:
                continue
            group = groups[0]
            keys = list_of(group, "keys")
            athletes = [a for a in list_of(group, "athletes") if isinstance(a, dict)]
            starters = [a for a in athletes if a.get("starter")] or athletes[:5]
            players = []
            for a in starters:
                athlete = box(a.get("athlete"))
                pos = box(athlete.get("position"))
                values = a.get("stats") if isinstance(a.get("stats"), list) else []
                stat = ""
                if sport == "basketball" and "points" in keys:
                    idx = keys.index("points")
                    if idx < len(values):
                        stat = "{} PTS".format(values[idx])
                players.append({
                    "num": str(athlete.get("jersey", "")),
                    "name": athlete.get("shortName") or athlete.get("displayName", "?"),
                    "pos": pos.get("abbreviation", ""),
                    "stat": stat,
                })
            if not players:
                continue
            team = box(entry.get("team"))
            # The label comes from the group itself when ESPN names it, so the
            # panel can never caption one team's forwards as another's defence.
            # Hockey marks no starters: this is the first line, not a five.
            given = fold(group.get("name") or group.get("displayName") or "").strip()
            if given in ("forwards", "defenses", "defence", "goalies"):
                # Fixed literals: this string is rendered as a heading, and
                # the payload must not decide its length.
                group_label = {"forwards": "Forwards", "defenses": "Defenses",
                               "defence": "Defences", "goalies": "Goalies"}[given]
            elif sport == "basketball":
                group_label = "Starters"
            else:
                group_label = "Starters"
            lineups.append({"side": "", "label": group_label,
                            "team": str(team.get("abbreviation", ""))[:16],
                            "players": players[:5]})
            if len(lineups) >= 2:
                break

    # Text commentary (play-by-play), most recent first. `commentary` is a
    # soccer-only key; other sports get the tail of `plays`.
    commentary = []
    for item in list_of(data, "commentary"):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        commentary.append({
            "clock": str(box(item.get("time")).get("displayValue") or "")[:30],
            "text": text[:300],
        })
    if not commentary:
        # Non-blocking plays only: the scoring plays are already the timeline,
        # and printing them twice in two adjacent sections reads as a bug.
        for play in plays:
            if play.get("scoringPlay"):
                continue
            text = str(play.get("text") or "").strip()
            if not text:
                continue
            period = box(play.get("period")).get("displayValue", "")
            clock = box(play.get("clock")).get("displayValue", "")
            commentary.append({
                "clock": "{} {}".format(period, clock)[:30].strip(),
                "text": text[:300],
            })
        commentary = commentary[-15:]
    commentary = commentary[-15:][::-1]

    news = [{
        "headline": str(a.get("headline") or "")[:300],
        "description": str(a.get("description") or "")[:180],
        "link": str(box(box(a.get("links")).get("web")).get("href") or ""),
        "published": str(a.get("published") or ""),
        "league": "",
    } for a in list_of(box(data.get("news")), "articles")[:5] if isinstance(a, dict)]

    # The header can be partial: a match we cannot describe must not take the
    # stats, timeline and lineups we already built down with it.
    try:
        events = [e for e in [normalize_event(league, header)] if e["id"]]
    except Exception as exc:
        sys.stderr.write("live-scores: summary header {}: {}\n".format(event_id, exc))
        events = []
    match = events[0] if events else {}
    if match:
        # The "header" scoreboard has no scores: take them from competitors.
        comps = [c for c in list_of(header, "competitors") if isinstance(c, dict)]
        for side, key in (("home", "home"), ("away", "away")):
            comp = next((c for c in comps if c.get("homeAway") == side), {})
            if comp:
                match[key] = competitor_info(comp)
    return {"match": match, "stats": stats, "timeline": timeline,
            "lineups": lineups, "commentary": commentary,
            "news": news, "error": ""}


def fetch_league_teams(league):
    """Every team in a league, with logo: this is the searchable catalog."""
    try:
        data = http_get_json("{}/{}/teams?limit=100".format(API, league))
    except Exception as exc:
        sys.stderr.write("live-scores teams {}: {}\n".format(league, exc))
        return []
    sports = [s for s in list_of(data, "sports") if isinstance(s, dict)]
    n_sports = len(sports)
    out = []
    for sport in sports:
        for lg in list_of(sport, "leagues"):
            if not isinstance(lg, dict):
                continue
            for entry in list_of(lg, "teams"):
                if not isinstance(entry, dict):
                    continue
                team = box(entry.get("team"))
                logos = [str(box(l).get("href") or "") for l in list_of(team, "logos")
                         if "dark" not in str(box(l).get("rel", ""))]
                logo = logos[0] if logos else ""
                out.append({
                    "id": str(team.get("id", "")),
                    "label": str(team.get("displayName", "?")),
                    "league": league,
                    "logo": approved_logo(logo),
                    "tokens": team_tokens(team),
                })
    sys.stderr.write("live-scores teams {}: {} sports -> {} teams\n".format(league, n_sports, len(out)))
    return out


def teams_payload(leagues_raw):
    leagues = valid_leagues_or_empty(leagues_raw)
    catalog, seen = [], set()
    if leagues:
        with futures.ThreadPoolExecutor(max_workers=min(4, len(leagues))) as pool:
            for teams in pool.map(safe_teams, leagues):
                for team in teams:
                    key = (team["league"], team["id"])
                    if key not in seen:
                        seen.add(key)
                        catalog.append(team)
    # Disk cache: if a league comes back empty this time (ESPN hiccup),
    # reuse saved teams instead of wiping half the search.
    catalog = merge_teams_cache(leagues, catalog)
    if not catalog:
        # Fully offline: at least the classic favorites stay selectable.
        catalog = [{"id": t["id"], "label": t["label"], "league": t["league"],
                    "logo": "", "tokens": t["tokens"]} for t in TEAMS]
    catalog.sort(key=lambda t: (t["league"], t["label"]))
    return {"teams": catalog}


def safe_teams(league):
    """One broken league must never abort the other ones."""
    try:
        return fetch_league_teams(league)
    except Exception as exc:
        sys.stderr.write("live-scores teams {}: FATAL {}\n".format(league, exc))
        return []


def teams_cache_path():
    return os.path.join(plugin_cache_root(), "teams.json")


def safe_team(team):
    """Normalise one catalog entry, fresh or cached.

    The cache is a file on disk: a tampered entry must not reach QML's
    Image.source as file:// or plain http, and must not be written back.
    """
    if not isinstance(team, dict):
        return None
    league = team.get("league")
    if not isinstance(league, str) or league not in LEAGUES:
        return None
    logo = team.get("logo") if isinstance(team.get("logo"), str) else ""
    label = str(team.get("label", "?"))
    raw_tokens = team.get("tokens") if isinstance(team.get("tokens"), list) else []
    tokens = sorted({str(t) for t in raw_tokens
                     if isinstance(t, (str, int, float)) and str(t)})
    if not tokens:
        # An older cache entry without tokens must stay searchable: derive
        # them from the label the same way a fresh catalog entry is built.
        tokens = [fold(label)] if fold(label) else []
    return {
        "id": str(team.get("id", "")),
        "label": label,
        "league": league,
        "logo": approved_logo(logo),
        "tokens": tokens,
    }


def merge_teams_cache(leagues, fresh):
    try:
        with open(teams_cache_path(), encoding="utf-8") as fh:
            cached = json.load(fh)
    except Exception:
        cached = []
    if not isinstance(cached, list):
        cached = []
    fresh_keys = set((t["league"], t["id"]) for t in fresh)
    merged = list(fresh)
    for team in cached:
        team = safe_team(team)
        if team is None:
            continue
        key = (team["league"], team["id"])
        if team.get("league") in leagues and key not in fresh_keys:
            merged.append(team)
            fresh_keys.add(key)
    try:
        path = teams_cache_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(merged, fh, ensure_ascii=False)
    except Exception as exc:
        sys.stderr.write("live-scores cache: {}\n".format(exc))
    return merged


def capped_json(payload, max_bytes=None):
    """Serialize payload, replacing an oversized document with a clean error.

    The QML side parses stdout in one piece, so the helper must never print
    more than MAX_OUTPUT_BYTES. A hostile payload that would cross the cap
    becomes a small, valid document with `error` set instead of a partial
    JSON string the shell would try to buffer.
    """
    limit = MAX_OUTPUT_BYTES if max_bytes is None else max(0, int(max_bytes))
    try:
        raw = json.dumps(payload, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"error": "serialize-failed: {}".format(str(exc)[:80])})
    if len(raw.encode("utf-8")) <= limit:
        return raw
    minimal = json.dumps({"error": "output-too-large"}, separators=(",", ":"))
    sys.stderr.write("live-scores: output too large (limit {} bytes)\n".format(limit))
    if len(minimal.encode("utf-8")) <= limit:
        return minimal
    # Absurdly small cap: keep at least the shortest valid document that fits.
    for candidate in ("{}", ""):
        if len(candidate.encode("utf-8")) <= limit:
            return candidate
    return ""


def main(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--favorites", default="inter,juventus,milan,napoli,roma")
    parser.add_argument("--leagues", default=",".join(LEAGUES))
    parser.add_argument("--summary", nargs=2, metavar=("LEAGUE", "EVENT_ID"))
    parser.add_argument("--teams", action="store_true")
    parser.add_argument("--logo", metavar="URL")
    parser.add_argument("--prune-logos", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.prune_logos:
            payload = prune_logo_cache()
        elif args.logo:
            payload = logo_payload(args.logo)
        elif args.teams:
            payload = teams_payload(args.leagues)
        elif args.summary:
            payload = summary_payload(args.summary[0], args.summary[1])
        else:
            payload = scoreboard_payload(args.favorites, args.leagues)
    except Exception as exc:
        payload = {"live": [], "upcoming": [], "results": [], "news": [],
                   "error": str(exc)[:200]}
    sys.stdout.write(capped_json(payload))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
