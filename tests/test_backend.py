"""live-scores backend tests: fixtures only, no network."""
import datetime as dt
import json
import os
import sys
import unittest

sys.path.insert(0, "..")
import fetch_scores as fs

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def load_fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return json.load(fh)


def fake_comp(name, abbr, score, home_away, tid="0"):
    return {"homeAway": home_away, "score": score,
            "team": {"id": tid, "displayName": name, "abbreviation": abbr,
                     "logo": "https://x/{}.png".format(abbr)}}


def fake_event(eid="1", state="in", clock="67'", detail="2nd Half - 67'", date="2026-10-25T18:00Z"):
    return {"id": eid, "date": date,
            "status": {"displayClock": clock,
                       "type": {"state": state, "shortDetail": detail,
                                "detail": detail}},
            "competitions": [{"competitors": [
                fake_comp("Internazionale", "INT", "2", "home", "110"),
                fake_comp("Juventus", "JUV", "1", "away", "111")]}]}


class TestLeagues(unittest.TestCase):
    def test_bare_slug_becomes_soccer(self):
        self.assertEqual(fs.normalize_league("ita.1"), "soccer/ita.1")

    def test_explicit_sport(self):
        self.assertEqual(fs.normalize_league("basketball/nba"),
                         "basketball/nba")

    def test_unknown(self):
        self.assertEqual(fs.normalize_league("xxx"), "")

    def test_league_names_default(self):
        self.assertEqual(fs.league_names(""), [])
        self.assertEqual(fs.valid_leagues_or_empty("nonsense"), [])
        self.assertIn("soccer/ita.1", fs.valid_leagues_or_empty(""))
        self.assertIn("basketball/nba", fs.valid_leagues_or_empty(""))

    def test_retired_leagues_are_gone(self):
        # ESPN stopped publishing these: no more empty scoreboards claimed
        # as coverage.
        for slug in ("basketball/euroleague", "basketball/lba"):
            self.assertNotIn(slug, fs.LEAGUES)
            self.assertIn(slug, fs.RETIRED_LEAGUES)

    def test_stale_setting_with_only_retired_leagues_falls_back(self):
        # A saved setting naming only retired leagues must not switch the
        # widget off (which would look like a broken plugin).
        stale = "basketball/euroleague,basketball/lba"
        self.assertTrue(fs.retired_leagues_in(stale))
        self.assertIn("soccer/ita.1", fs.valid_leagues_or_empty(stale))

    def test_unknown_setting_still_returns_nothing(self):
        # Genuine junk (not a retired league) stays an explicit empty list.
        self.assertEqual(fs.valid_leagues_or_empty("zzz,qqq"), [])

    def test_link_nba(self):
        # ESPN serves basketball pages under the league slug; /basketball/... 404s.
        self.assertEqual(fs.espn_link("basketball/nba", "9"),
                         "https://www.espn.com/nba/game/_/gameId/9")

    def test_link_nhl(self):
        self.assertEqual(fs.espn_link("hockey/nhl", "9"),
                         "https://www.espn.com/nhl/game/_/gameId/9")

    def test_link_soccer(self):
        self.assertEqual(fs.espn_link("soccer/ita.1", "9"),
                         "https://www.espn.com/soccer/match/_/gameId/9")

    def test_link_never_uses_the_sport_as_the_first_segment_for_non_soccer(self):
        for league in ("basketball/nba", "hockey/nhl"):
            url = fs.espn_link(league, "9")
            sport = league.split("/")[0]
            self.assertNotIn("/{}/".format(sport), url.replace("https://www.espn.com/", ""))


class TestFinishedResult(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 1, 20, 0, tzinfo=dt.timezone.utc)

    def test_parse_iso_variants(self):
        self.assertEqual(fs.parse_iso("2026-12-01T18:00Z"),
                         dt.datetime(2026, 12, 1, 18, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(fs.parse_iso("2026-12-01T18:00:00+0000"),
                         dt.datetime(2026, 12, 1, 18, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(fs.parse_iso("2026-12-01T20:00:00+02:00"),
                         dt.datetime(2026, 12, 1, 18, 0, tzinfo=dt.timezone.utc))

    def test_parse_iso_never_raises(self):
        # One malformed date must not empty the whole payload.
        for junk in ("", None, "not-a-date", 12, "2026-13-45T99:99Z"):
            self.assertIsNone(fs.parse_iso(junk))

    def test_is_finished(self):
        self.assertTrue(fs.is_finished({"state": "post", "detail": "FT"}))
        self.assertTrue(fs.is_finished({"state": "post", "detail": "Final"}))
        self.assertFalse(fs.is_finished({"state": "in", "detail": "1st Half"}))
        # "post" is also what ESPN returns for these: never a result.
        for detail in ("Postponed", "Canceled", "Suspended", "Abandoned"):
            self.assertFalse(fs.is_finished({"state": "post", "detail": detail}))

    def test_finished_recently_keeps_the_whole_day(self):
        m = fs.normalize_event("soccer/ita.1",
                               fake_event(state="post", detail="FT",
                                          date="2026-12-01T08:00Z"))
        self.assertTrue(fs.finished_recently(m, self.NOW))
        # Overnight: a match that started yesterday evening is still there.
        overnight = fs.normalize_event("basketball/nba",
                                       fake_event(state="post", detail="Final",
                                                  date="2026-11-30T23:30Z"))
        self.assertTrue(fs.finished_recently(overnight, self.NOW))

    def test_finished_recently_drops_old_matchdays(self):
        old = fs.normalize_event("soccer/uefa.champions",
                                 fake_event(state="post", detail="FT",
                                            date="2026-11-25T20:00Z"))
        self.assertFalse(fs.finished_recently(old, self.NOW))
        live = fs.normalize_event("soccer/ita.1", fake_event(state="in"))
        self.assertFalse(fs.finished_recently(live, self.NOW))

    def test_progress_key_orders_basketball_clock_numerically(self):
        # "5:23" is LATER than "10:45" but sorts before it as a string.
        early = fs.normalize_event("basketball/nba",
                                   fake_event(state="in", clock="10:45", detail="Q2"))
        early["period"] = 2
        late = fs.normalize_event("basketball/nba",
                                  fake_event(state="in", clock="5:23", detail="Q2"))
        late["period"] = 2
        self.assertGreater(late["progress"], early["progress"])

    def test_hostile_event_strings_are_bounded(self):
        # Nothing from the feed reaches a Text element unbounded.
        event = {"id": "1" * 500, "date": "2026-12-01T19:00Z",
                 "status": {"displayClock": "9" * 500, "period": 3.0,
                            "type": {"state": "in", "shortDetail": "y" * 900,
                                     "detail": "z" * 900}},
                 "competitions": [{"competitors": [
                     {"homeAway": "home", "score": "9" * 200,
                      "team": {"id": "a" * 200, "displayName": "A" * 5000,
                               "abbreviation": "B" * 300}},
                     {"homeAway": "away", "score": "1",
                      "team": {"id": "b", "displayName": "C", "abbreviation": "D"}}]}]}
        m = fs.normalize_event("soccer/ita.1", event)
        self.assertLessEqual(len(m["label"]), 40)
        self.assertLessEqual(len(m["detail"]), 60)
        self.assertLessEqual(len(m["home"]["name"]), 80)
        self.assertLessEqual(len(m["home"]["abbr"]), 16)
        self.assertLessEqual(len(m["home"]["score"]), 12)
        self.assertLessEqual(len(m["home"]["id"]), 32)

    def test_progress_key_orders_soccer_minutes(self):
        m30 = fs.normalize_event("soccer/ita.1", fake_event(clock="30'"))
        m67 = fs.normalize_event("soccer/ita.1", fake_event(clock="67'"))
        self.assertGreater(m67["progress"], m30["progress"])

    def test_match_label_per_sport(self):
        soccer = fs.normalize_event("soccer/ita.1", fake_event(clock="67'"))
        self.assertEqual(soccer["label"], "67'")
        final = fs.normalize_event("soccer/ita.1",
                                   fake_event(state="post", detail="FT"))
        self.assertEqual(final["label"], "FT")
        nba = fs.normalize_event("basketball/nba",
                                 fake_event(state="in", clock="5:23", detail="3rd Quarter"))
        nba["period"] = 3
        self.assertEqual(fs.match_label(nba), "Q3 5:23")
        nhl = fs.normalize_event("hockey/nhl",
                                 fake_event(state="in", clock="12:04", detail="2nd Period"))
        nhl["period"] = 2
        self.assertEqual(fs.match_label(nhl), "P2 12:04")
        nba_final = fs.normalize_event("basketball/nba",
                                       fake_event(state="post", detail="Final"))
        self.assertEqual(nba_final["label"], "Final")

    def test_scheduled_match_has_no_fake_clock(self):
        m = fs.normalize_event("soccer/ita.1",
                               fake_event(state="pre", clock="0'", detail="Scheduled"))
        self.assertEqual(m["label"], "Scheduled")


class TestPayloadResults(unittest.TestCase):
    """scoreboard_payload with an injected HTTP layer: no network."""

    def setUp(self):
        self.real = fs.http_get_json
        self.real_news = fs.fetch_news
        self.now = dt.datetime(2026, 12, 1, 21, 0, tzinfo=dt.timezone.utc)
        fs.fetch_news = lambda league, limit=5: []

    def tearDown(self):
        fs.http_get_json = self.real
        fs.fetch_news = self.real_news

    def test_only_recent_results_are_kept_and_newest_is_last_result(self):
        board = {"events": [
            # Stale matchday: the bug (Champions games from a week ago).
            fake_event("old", state="post", detail="FT", date="2026-11-25T20:00Z"),
            fake_event("new", state="post", detail="FT", date="2026-12-01T19:45Z"),
            fake_event("live", state="in", clock="67'", date="2026-12-01T19:00Z"),
        ]}
        fs.http_get_json = lambda url: board
        out = fs.scoreboard_payload("inter", "soccer/ita.1")
        self.assertEqual([m["id"] for m in out["results"]], ["new"])
        self.assertEqual(out["lastResult"]["id"], "new")
        self.assertTrue(out["results"][0]["finished"])
        self.assertEqual(out["live"][0]["id"], "live")

    def test_no_result_gives_null_last_result(self):
        fs.http_get_json = lambda url: {"events": []}
        out = fs.scoreboard_payload("inter", "soccer/ita.1")
        self.assertEqual(out["results"], [])
        self.assertIsNone(out["lastResult"])

    def test_board_jobs_look_back_one_day(self):
        # A game that ended after midnight must still be found: without
        # yesterday in the list, the result disappears at 00:00.
        jobs = fs.board_jobs(["soccer/ita.1"], dt.date(2026, 12, 1))
        days = [d for _lg, d in jobs]
        self.assertIn(None, days)
        self.assertIn("20261130", days)
        self.assertIn("20261204", days)

    def test_postponed_is_not_a_result(self):
        board = {"events": [fake_event("p", state="post", detail="Postponed",
                                       date="2026-12-01T19:45Z")]}
        fs.http_get_json = lambda url: board
        out = fs.scoreboard_payload("inter", "soccer/ita.1")
        self.assertEqual(out["results"], [])
        self.assertIsNone(out["lastResult"])

    def test_bad_date_does_not_empty_the_payload(self):
        broken = fake_event("bad", state="in", clock="12'", date="????")
        good = fake_event("good", state="in", clock="34'", date="2026-12-01T19:00Z")
        fs.http_get_json = lambda url: {"events": [broken, good]}
        out = fs.scoreboard_payload("inter", "soccer/ita.1")
        self.assertEqual(sorted(m["id"] for m in out["live"]), ["bad", "good"])

    def test_live_sorted_by_progress_not_clock_string(self):
        # Same period: "9:00" has more time left than "12:00"? No — in the
        # clock text "12:00" < "9:00", so descending text order puts "9:00"
        # (earlier in the quarter) on top. Progress must put "9:00" first.
        early = fake_event("early", state="in", clock="9:00", detail="3rd Quarter",
                           date="2026-12-01T19:00Z")
        late = fake_event("late", state="in", clock="12:00".replace("12:00", "2:00"),
                          detail="3rd Quarter", date="2026-12-01T19:00Z")
        for e in (early, late):
            e["status"]["period"] = 3
        fs.http_get_json = lambda url: {"events": [early, late]}
        out = fs.scoreboard_payload("", "basketball/nba")
        # 12:00 remaining is EARLIER than 9:00 remaining, so "late" (2:00) leads.
        self.assertEqual([m["id"] for m in out["live"]], ["late", "early"])

    def test_live_sorted_across_periods(self):
        q2 = fake_event("q2", state="in", clock="1:00", detail="2nd Quarter",
                        date="2026-12-01T19:00Z")
        q4 = fake_event("q4", state="in", clock="9:00", detail="4th Quarter",
                        date="2026-12-01T19:00Z")
        for e, period in ((q2, 2), (q4, 4)):
            e["status"]["period"] = period
        fs.http_get_json = lambda url: {"events": [q2, q4]}
        out = fs.scoreboard_payload("", "basketball/nba")
        self.assertEqual([m["id"] for m in out["live"]], ["q4", "q2"])


class TestMatching(unittest.TestCase):
    def test_fold_strips_accents(self):
        self.assertEqual(fs.fold("Atlético"), "atletico")

    def test_parse_favorites(self):
        self.assertEqual(fs.parse_favorites("Inter, JUVENTUS ; milan"),
                         ["inter", "juventus", "milan"])

    def test_catalog_match(self):
        matchers = fs.favorite_matchers(["inter"])
        match = {"league": "soccer/ita.1",
                 "home": {"name": "Internazionale", "abbr": "INT"},
                 "away": {"name": "Juventus", "abbr": "JUV"}}
        self.assertTrue(fs.match_is_favorite(match, matchers))

    def test_no_match(self):
        matchers = fs.favorite_matchers(["napoli"])
        match = {"league": "soccer/ita.1",
                 "home": {"name": "Internazionale", "abbr": "INT"},
                 "away": {"name": "Juventus", "abbr": "JUV"}}
        self.assertFalse(fs.match_is_favorite(match, matchers))

    def test_free_token(self):
        # Off-catalog word used as a keyword.
        matchers = fs.favorite_matchers(["como"])
        match = {"league": "soccer/ita.1",
                 "home": {"name": "Como 1907", "abbr": "COM"},
                 "away": {"name": "Torino", "abbr": "TOR"}}
        self.assertTrue(fs.match_is_favorite(match, matchers))

    def test_int_does_not_match_saint(self):
        # "int" (Inter) is inside "saint" (Saint-Germain): whole words, no match.
        matchers = fs.favorite_matchers(["inter"])
        match = {"league": "soccer/fra.1",
                 "home": {"name": "Paris Saint-Germain", "abbr": "PSG"},
                 "away": {"name": "Olympique Lyonnais", "abbr": "OL"}}
        self.assertFalse(fs.match_is_favorite(match, matchers))

    def test_mil_does_not_match_milwaukee(self):
        # Same abbreviation, different sport: no NBA for Milan fans.
        matchers = fs.favorite_matchers(["milan"])
        match = {"league": "basketball/nba",
                 "home": {"name": "Milwaukee Bucks", "abbr": "MIL"},
                 "away": {"name": "Indiana Pacers", "abbr": "IND"}}
        self.assertFalse(fs.match_is_favorite(match, matchers))

    def test_direct_id(self):
        matchers = fs.favorite_matchers(["133730"])
        match = {"league": "basketball/nba",
                 "home": {"id": "133730", "name": "LA Lakers", "abbr": "LAL"},
                 "away": {"id": "5", "name": "Portland", "abbr": "POR"}}
        self.assertTrue(fs.match_is_favorite(match, matchers))


class TestNormalize(unittest.TestCase):
    def test_live(self):
        m = fs.normalize_event("soccer/ita.1", fake_event())
        self.assertEqual(m["state"], "in")
        self.assertEqual(m["home"]["abbr"], "INT")
        self.assertEqual(m["home"]["id"], "110")
        self.assertEqual(m["away"]["score"], "1")
        self.assertEqual(m["clock"], "67'")
        self.assertTrue(m["home"]["logo"].endswith("INT.png"))
        self.assertIn("gameId/1", m["espnLink"])
        self.assertIn("/soccer/match/", m["espnLink"])

    def test_finished(self):
        m = fs.normalize_event("soccer/ita.1", fake_event(state="post", detail="FT"))
        self.assertEqual(m["state"], "post")
        self.assertEqual(m["detail"], "FT")


class TestSummary(unittest.TestCase):
    def test_stats_mapping(self):
        real = fs.http_get_json
        fs.http_get_json = lambda url: {
            "header": {"competitions": [{"id": "9",
                                         "competitors": [],
                                         "details": [
                                             {"clock": {"displayValue": "65'"},
                                              "scoringPlay": True,
                                              "redCard": False,
                                              "yellowCard": False,
                                              "penaltyKick": False,
                                              "participants": [{"athlete": {"displayName": "Tizio"}}],
                                              "team": {"abbreviation": "INT"}}]}]},
            "boxscore": {"teams": [
                {"homeAway": "home",
                 "statistics": [{"name": "possessionPct", "displayValue": "60"},
                                {"name": "yellowCards", "displayValue": "1"}]},
                {"homeAway": "away",
                 "statistics": [{"name": "possessionPct", "displayValue": "40"},
                                {"name": "yellowCards", "displayValue": "3"}]}]},
            "rosters": [
                {"homeAway": "home", "team": {"abbreviation": "INT"},
                 "roster": [{"starter": True, "jersey": "1",
                             "athlete": {"shortName": "M. Rossi",
                                         "displayName": "Mario Rossi"},
                             "position": {"abbreviation": "G"}}]},
                {"homeAway": "away", "team": {"abbreviation": "JUV"},
                 "roster": []}],
            "commentary": [
                {"time": {"displayValue": "65'"},
                 "text": "Tizio scores!"},
                 {"time": {"displayValue": ""}, "text": "   "}],
            "news": {"articles": []}}
        try:
            out = fs.summary_payload("soccer/ita.1", "9")
        finally:
            fs.http_get_json = real
        poss = next(s for s in out["stats"] if s["label"] == "Possession %")
        self.assertEqual((poss["home"], poss["away"]), ("60", "40"))
        # Rows with no data on either side disappear (e.g. Saves).
        self.assertFalse([s for s in out["stats"] if s["label"] == "Saves"])
        self.assertEqual(len(out["timeline"]), 1)
        self.assertIn("Goal", out["timeline"][0]["text"])
        self.assertEqual(out["timeline"][0]["kind"], "goal")
        self.assertEqual(len(out["lineups"]), 2)
        self.assertEqual(out["lineups"][0]["players"][0]["name"], "M. Rossi")
        # Commentary skips blank rows, most recent first.
        self.assertEqual(len(out["commentary"]), 1)
        self.assertEqual(out["commentary"][0]["clock"], "65'")

    def test_basketball_summary_is_not_empty(self):
        """The reported bug: an NBA game used to come back with no detail.

        Fixture recorded from event 401910064 (Houston 110 - 105 LA Lakers).
        """
        fixture = load_fixture("nba_summary.json")
        real = fs.http_get_json
        fs.http_get_json = lambda url: fixture
        try:
            out = fs.summary_payload("basketball/nba", "401910064")
        finally:
            fs.http_get_json = real
        # Stats use the basketball keys, not the soccer ones.
        labels = [s["label"] for s in out["stats"]]
        self.assertIn("Field goals", labels)
        self.assertIn("Rebounds", labels)
        self.assertFalse([s for s in out["stats"] if s["label"] == "Possession %"])
        self.assertGreater(len(out["stats"]), 5)
        # Lineups come from boxscore.players: five starters per side.
        self.assertEqual(len(out["lineups"]), 2)
        for lineup in out["lineups"]:
            self.assertEqual(len(lineup["players"]), 5)
            self.assertTrue(all(p["stat"].endswith("PTS") for p in lineup["players"]))
        # Timeline comes from the scoring plays, capped, newest last.
        self.assertGreater(len(out["timeline"]), 0)
        # 24 scoring plays in the fixture: the cap must bite, or an NBA game
        # renders a hundred rows in the panel.
        self.assertEqual(len(out["timeline"]), 15)
        self.assertTrue(all(t["kind"] == "score" for t in out["timeline"]))
        self.assertRegex(out["timeline"][0]["text"], r"[A-Za-z]")
        # Commentary falls back to the plays.
        self.assertGreater(len(out["commentary"]), 0)
        self.assertLessEqual(len(out["commentary"]), 15)

    def test_stat_keys_exist_in_the_real_basketball_payload(self):
        """Guard against ESPN renaming keys: a stale table yields an empty panel."""
        fixture = load_fixture("nba_summary.json")
        present = set()
        for team in fixture["boxscore"]["teams"]:
            present.update(s["name"] for s in team["statistics"])
        for _label, key in fs.STAT_ROWS_BY_SPORT["basketball"]:
            self.assertIn(key, present)

    def test_every_sport_has_a_stat_table(self):
        for sport in ("soccer", "basketball", "hockey"):
            self.assertTrue(fs.STAT_ROWS_BY_SPORT[sport])
            labels = [label for label, _ in fs.STAT_ROWS_BY_SPORT[sport]]
            self.assertEqual(len(labels), len(set(labels)))

    def test_unknown_sport_falls_back_to_soccer_rows(self):
        real = fs.http_get_json
        saved = dict(fs.LEAGUES)
        fs.LEAGUES["football/usa.1"] = "Test Football"
        fs.http_get_json = lambda url: {"header": {"competitions": [{}]},
                                        "boxscore": {"teams": [
                                            {"homeAway": "home",
                                             "statistics": [{"name": "totalShots",
                                                             "displayValue": "5"}]}]}}
        try:
            out = fs.summary_payload("football/usa.1", "9")
        finally:
            fs.http_get_json = real
            fs.LEAGUES.clear()
            fs.LEAGUES.update(saved)
        self.assertEqual(out["stats"][0]["label"], "Total shots")

    def test_period_never_raises(self):
        # A hostile/garbled period must not blank the summary.
        for bad in ("abc", "2.5", {"evil": 1}, None, [], True, float("nan")):
            m = {"league": "basketball/nba", "period": bad, "clock": "5:23",
                 "state": "in", "detail": ""}
            self.assertIsInstance(fs.progress_key(m), int)
            self.assertIsInstance(fs.match_label(m), str)
        self.assertEqual(fs.period_number({"period": "3"}), 3)
        self.assertEqual(fs.period_number({"period": True}), 0)

    def test_float_period_is_accepted(self):
        # ESPN ships 3.0 in some payloads: it is the third period, not zero.
        self.assertEqual(fs.period_number({"period": 3.0}), 3)
        self.assertEqual(fs.period_number({"period": "3.0"}), 0)
        self.assertEqual(fs.period_number({"period": 3.5}), 0)
        m = {"league": "basketball/nba", "period": 3.0, "clock": "5:23",
             "state": "in", "detail": ""}
        self.assertEqual(fs.match_label(m), "Q3 5:23")

    def test_upcoming_sort_survives_a_bad_date(self):
        # Mixed date types used to raise and empty the whole board.
        board = {"events": [
            fake_event("bad", state="pre", detail="Scheduled", date=12345),
            fake_event("good", state="pre", detail="Scheduled",
                       date="2026-12-04T19:45Z"),
        ]}
        real = fs.http_get_json
        real_news = fs.fetch_news
        fs.http_get_json = lambda url: board
        fs.fetch_news = lambda league, limit=5: []
        try:
            out = fs.scoreboard_payload("", "soccer/ita.1")
        finally:
            fs.http_get_json = real
            fs.fetch_news = real_news
        self.assertEqual(sorted(m["id"] for m in out["upcoming"]), ["bad", "good"])

    def test_live_rows_are_capped(self):
        events = [fake_event(str(i), state="in", clock="%d'" % (i % 90))
                  for i in range(40)]
        real = fs.http_get_json
        real_news = fs.fetch_news
        fs.http_get_json = lambda url: {"events": events}
        fs.fetch_news = lambda league, limit=5: []
        try:
            out = fs.scoreboard_payload("", "soccer/ita.1")
        finally:
            fs.http_get_json = real
            fs.fetch_news = real_news
        self.assertEqual(len(out["live"]), 10)

    def test_non_https_logos_are_dropped(self):
        # Image.source must never take a file:// or plain http URL.
        game = fake_event()
        comps = game["competitions"][0]["competitors"]
        comps[0]["team"]["logo"] = "file:///etc/passwd"
        comps[1]["team"]["logo"] = "http://evil.example/x.png"
        m = fs.normalize_event("soccer/ita.1", game)
        self.assertEqual(m["home"]["logo"], "")
        self.assertEqual(m["away"]["logo"], "")

    def test_soccer_timeline_is_bounded(self):
        details = [{"clock": {"displayValue": "%d'" % i}, "scoringPlay": True,
                    "participants": [{"athlete": {"displayName": "A" * 5000}}]}
                   for i in range(200)]
        real = fs.http_get_json
        fs.http_get_json = lambda url: {
            "header": {"competitions": [{"id": "9", "details": details}]},
            "boxscore": {"teams": []}}
        try:
            out = fs.summary_payload("soccer/ita.1", "9")
        finally:
            fs.http_get_json = real
        self.assertEqual(len(out["timeline"]), 15)
        self.assertTrue(all(len(t["text"]) <= 300 for t in out["timeline"]))

    def test_summary_survives_a_garbled_header(self):
        real = fs.http_get_json
        fixture = load_fixture("nba_summary.json")
        fixture["header"]["competitions"][0]["status"] = {"period": {"evil": 1}}
        fs.http_get_json = lambda url: fixture
        try:
            out = fs.summary_payload("basketball/nba", "401910064")
        finally:
            fs.http_get_json = real
        # The detail view still has its stats and lineups.
        self.assertGreater(len(out["stats"]), 0)
        self.assertEqual(len(out["lineups"]), 2)

    def test_summary_survives_a_header_that_cannot_be_parsed(self):
        # normalize_event raises on a non-dict status: the stats and lineups
        # already built must still come back.
        real = fs.http_get_json
        fixture = load_fixture("nba_summary.json")
        fixture["header"]["competitions"][0]["status"] = "not-a-dict"
        fs.http_get_json = lambda url: fixture
        try:
            out = fs.summary_payload("basketball/nba", "401910064")
        finally:
            fs.http_get_json = real
        self.assertEqual(out["match"], {})
        self.assertGreater(len(out["stats"]), 0)
        self.assertEqual(len(out["lineups"]), 2)

    def test_lineup_groups_are_capped(self):
        fixture = load_fixture("nba_summary.json")
        fixture["boxscore"]["players"] = fixture["boxscore"]["players"] * 500
        real = fs.http_get_json
        fs.http_get_json = lambda url: fixture
        try:
            out = fs.summary_payload("basketball/nba", "401910064")
        finally:
            fs.http_get_json = real
        self.assertEqual(len(out["lineups"]), 2)

    def test_stats_less_lineup_entry_does_not_displace_a_real_team(self):
        # Capping before the "skip entries without statistics" filter would
        # drop one of the two real sides.
        fixture = load_fixture("nba_summary.json")
        fixture["boxscore"]["players"].insert(
            0, {"team": {"abbreviation": "XXX"}, "statistics": []})
        real = fs.http_get_json
        fs.http_get_json = lambda url: fixture
        try:
            out = fs.summary_payload("basketball/nba", "401910064")
        finally:
            fs.http_get_json = real
        self.assertEqual([l["team"] for l in out["lineups"]], ["LAL", "HOU"])

    def test_summary_survives_non_dict_containers(self):
        # Every container is untrusted: none of these may blank the summary.
        real = fs.http_get_json
        base = load_fixture("nba_summary.json")
        for key, value in (("header", "oops"), ("header", None), ("header", []),
                           ("boxscore", "bad"), ("plays", "bad"),
                           ("rosters", "bad"), ("commentary", "bad")):
            payload = dict(base)
            payload[key] = value
            fs.http_get_json = lambda url, p=payload: p
            try:
                out = fs.summary_payload("basketball/nba", "401910064")
            finally:
                fs.http_get_json = real
            self.assertIn("stats", out)
            self.assertIn("timeline", out)
        # Garbled inner list: the scoring timeline comes from plays and survives.
        payload = load_fixture("nba_summary.json")
        payload["header"]["competitions"][0]["details"] = "nope"
        payload["header"]["competitions"][0]["competitors"] = ["x", None]
        fs.http_get_json = lambda url: payload
        try:
            out = fs.summary_payload("basketball/nba", "401910064")
        finally:
            fs.http_get_json = real
        self.assertGreater(len(out["stats"]), 0)
        self.assertGreater(len(out["timeline"]), 0)

    def test_non_string_logo_href_does_not_kill_a_league(self):
        # str(logo).startswith would raise and safe_teams would swallow the
        # whole league: a corrupt href must only blank that one logo.
        real = fs.http_get_json
        for href in (None, 7, {}, "https://x/1.png"):
            fs.http_get_json = lambda url, h=href: {"sports": [{"leagues": [{"teams": [
                {"team": {"id": "1", "displayName": "A",
                          "logos": [{"href": h, "rel": ["full"]}]}}]}]}]}
            try:
                out = fs.fetch_league_teams("soccer/ita.1")
            finally:
                fs.http_get_json = real
            self.assertEqual(len(out), 1, "href {!r} dropped the league".format(href))
            expected = "https://x/1.png" if href == "https://x/1.png" else ""
            self.assertEqual(out[0]["logo"], expected)

    def test_cached_team_logo_is_scheme_filtered(self):
        # The cache file is on disk: a tampered entry must not reach QML, and
        # must not be written back.
        real_path = fs.teams_cache_path
        path = "/tmp/live-scores-test-poison.json"
        fs.teams_cache_path = lambda: path
        try:
            with open(path, "w") as fh:
                json.dump([
                    {"id": "99", "label": "Evil", "league": "soccer/ita.1",
                     "logo": "file:///etc/passwd", "tokens": ["evil"]},
                    {"id": "98", "label": "Ok", "league": "soccer/ita.1",
                     "logo": "https://x/98.png", "tokens": ["ok"]},
                    "not-a-team",
                ], fh)
            merged = fs.merge_teams_cache(["soccer/ita.1"], [])
            with open(path) as fh:
                on_disk = json.load(fh)
        finally:
            fs.teams_cache_path = real_path
        by_id = {t["id"]: t for t in merged}
        self.assertEqual(by_id["99"]["logo"], "")
        self.assertEqual(by_id["98"]["logo"], "https://x/98.png")
        self.assertNotIn("not-a-team", [t.get("id") for t in on_disk])
        self.assertEqual({t["id"]: t for t in on_disk}["99"]["logo"], "")

    def test_cached_team_without_tokens_stays_searchable(self):
        real_path = fs.teams_cache_path
        path = "/tmp/live-scores-test-notokens.json"
        fs.teams_cache_path = lambda: path
        try:
            with open(path, "w") as fh:
                json.dump([{"id": "77", "label": "Como", "league": "soccer/ita.1",
                            "logo": "https://x/77.png"}], fh)
            merged = fs.merge_teams_cache(["soccer/ita.1"], [])
        finally:
            fs.teams_cache_path = real_path
        team = {t["id"]: t for t in merged}["77"]
        self.assertIn("como", team["tokens"])

    def test_live_total_reports_the_full_count(self):
        events = [fake_event(str(i), state="in", clock="%d'" % (i % 90))
                  for i in range(40)]
        real = fs.http_get_json
        real_news = fs.fetch_news
        fs.http_get_json = lambda url: {"events": events}
        fs.fetch_news = lambda league, limit=5: []
        try:
            out = fs.scoreboard_payload("", "soccer/ita.1")
        finally:
            fs.http_get_json = real
            fs.fetch_news = real_news
        self.assertEqual(len(out["live"]), 10)
        # The badge must say 40 live, not 10.
        self.assertEqual(out["liveTotal"], 40)

    def test_teams_payload(self):
        real = fs.http_get_json
        real_path = fs.teams_cache_path
        fs.http_get_json = lambda url: {"sports": [{"leagues": [{"teams": [
            {"team": {"id": "103", "displayName": "AC Milan",
                      "abbreviation": "MIL", "shortDisplayName": "Milan",
                      "slug": "ac-milan", "location": "Milan",
                      "logos": [{"href": "https://x/103.png",
                                 "rel": ["full", "default"]},
                                {"href": "https://x/103-dark.png",
                                 "rel": ["full", "dark"]}]}}]}]}]}
        fs.teams_cache_path = lambda: "/tmp/live-scores-test-teams.json"
        try:
            if os.path.exists("/tmp/live-scores-test-teams.json"):
                os.remove("/tmp/live-scores-test-teams.json")
            out = fs.teams_payload("soccer/ita.1")
        finally:
            fs.http_get_json = real
            fs.teams_cache_path = real_path
        self.assertEqual(len(out["teams"]), 1)
        team = out["teams"][0]
        self.assertEqual(team["id"], "103")
        self.assertEqual(team["logo"], "https://x/103.png")
        self.assertIn("milan", team["tokens"])
        self.assertIn("mil", team["tokens"])

    def test_national_team_aliases(self):
        self.assertIn("italia", fs.team_tokens({"displayName": "Italy"}))
        self.assertIn("francia", fs.team_tokens({"displayName": "France"}))
        self.assertNotIn("italia", fs.team_tokens({"displayName": "Inter"}))

    def test_hostile_league_names(self):
        # 50 junk entries + separators: no valid league → [].
        junk = ";".join("zzz%d" % i for i in range(50))
        self.assertEqual(fs.league_names(junk), [])
        self.assertEqual(fs.valid_leagues_or_empty(junk), [])
        # Empty string = default (all), not an error.
        self.assertIn("soccer/ita.1", fs.valid_leagues_or_empty(""))
        # Path traversal discarded.
        self.assertNotIn("../../etc", fs.league_names("../../etc,soccer/ita.1"))
        self.assertIn("soccer/ita.1", fs.league_names("../../etc,soccer/ita.1"))

    def test_scoreboard_invalid_leagues(self):
        out = fs.scoreboard_payload("inter", "spazzatura")
        self.assertEqual(out["live"], [])
        self.assertEqual(out["error"], "no-valid-leagues")

    def test_merge_corrupt_cache(self):
        real_path = fs.teams_cache_path
        fs.teams_cache_path = lambda: "/tmp/live-scores-test-corrupt.json"
        try:
            with open("/tmp/live-scores-test-corrupt.json", "w") as fh:
                fh.write('[1, "x", null]')
            merged = fs.merge_teams_cache(["soccer/ita.1"], [])
            self.assertEqual(merged, [])
        finally:
            fs.teams_cache_path = real_path

    def test_http_retry(self):
        # urlopen fails twice then succeeds: http_get_json must retry.
        real_urlopen = fs.urllib.request.urlopen
        calls = {"n": 0}

        class FakeResp:
            def read(self):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def flaky(req, timeout=None):
            calls["n"] += 1
            if calls["n"] < 3:
                raise fs.urllib.request.HTTPError(
                    req.full_url, 500, "boom", None, None)
            return FakeResp()

        fs.urllib.request.urlopen = flaky
        try:
            self.assertEqual(fs.http_get_json("https://x.test/y"), {"ok": True})
        finally:
            fs.urllib.request.urlopen = real_urlopen
        self.assertEqual(calls["n"], 3)


if __name__ == "__main__":
    unittest.main()
