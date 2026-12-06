"""Guard tests for the 1.6.2 hardening.

Every test here fails on 1.6.1: that code read whole responses, had no total
deadline, followed any redirect, accepted any https logo and buffered helper
stdout without a cap.
"""
import json
import os
import sys
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, "..")
import fetch_scores as fs


class ChunkedResponse:
    """A response whose body is produced lazily, never held whole."""

    def __init__(self, chunks, chunk_size=1024):
        self._chunks = iter(chunks)
        self._chunk_size = chunk_size
        self.served = 0

    def read(self, n=-1):
        if n is None or n < 0:
            n = self._chunk_size
        out = bytearray()
        while len(out) < n:
            try:
                piece = next(self._chunks)
            except StopIteration:
                break
            out.extend(piece)
        data = bytes(out[:n])
        self.served += len(data)
        return data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestResponseBounds(unittest.TestCase):
    def setUp(self):
        self.real_urlopen = fs.urllib.request.urlopen

    def tearDown(self):
        fs.urllib.request.urlopen = self.real_urlopen

    def test_oversized_response_aborts_before_full_read(self):
        body = [b"x" * 1024 for _ in range(8)]  # 8 KiB, cap set to 1 KiB
        resp = ChunkedResponse(body)
        real_cap = fs.MAX_RESPONSE_BYTES
        fs.MAX_RESPONSE_BYTES = 1024
        fs.urllib.request.urlopen = lambda req, timeout=None: resp
        try:
            with self.assertRaises(fs.ResponseTooLarge):
                fs.http_get_json(
                    "https://site.api.espn.com/apis/site/v2/sports/"
                    "soccer/ita.1/scoreboard", tries=1)
        finally:
            fs.MAX_RESPONSE_BYTES = real_cap
        self.assertLessEqual(resp.served, 1025,
                             "read did not stop at the cap: %d bytes served"
                             % resp.served)

    def test_slow_response_hits_total_deadline(self):
        class Slow:
            def __init__(self):
                self.sent = False

            def read(self, n=-1):
                time.sleep(0.08)
                if self.sent:
                    return b""
                self.sent = True
                return b"{}"

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        fs.urllib.request.urlopen = lambda req, timeout=None: Slow()
        start = time.monotonic()
        with self.assertRaises(fs.FetchDeadline):
            fs.read_capped(Slow(), 1024, time.monotonic() + 0.02)
        self.assertLess(time.monotonic() - start, 1.0)

    def test_deadline_is_not_reset_per_attempt(self):
        clock = [0.0]
        real_monotonic = fs.time.monotonic
        real_sleep = fs.time.sleep
        real_deadline = fs.FETCH_DEADLINE
        calls = []

        def opener(req, timeout=None):
            calls.append(timeout)
            clock[0] += 4.0
            raise urllib.error.URLError("down")

        try:
            fs.time.monotonic = lambda: clock[0]
            fs.time.sleep = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
            fs.FETCH_DEADLINE = 5.0
            fs.urllib.request.urlopen = opener
            with self.assertRaises(fs.FetchDeadline):
                fs.http_get_json(
                    "https://site.api.espn.com/apis/site/v2/sports/"
                    "soccer/ita.1/scoreboard", tries=3)
        finally:
            fs.time.monotonic = real_monotonic
            fs.time.sleep = real_sleep
            fs.FETCH_DEADLINE = real_deadline
        self.assertEqual(len(calls), 1,
                         "a retry restarted the budget instead of sharing it")

    def test_redirect_deadline_is_not_reset_either(self):
        clock = [10.0]
        real_monotonic = fs.time.monotonic
        req = urllib.request.Request("https://a.espncdn.com/i/x.png")
        try:
            fs.time.monotonic = lambda: clock[0]
            fs._redirect_state.state = {"hosts": fs.LOGO_HOSTS, "hops": 0,
                                        "deadline": 5.0}
            with self.assertRaises(fs.FetchDeadline):
                fs._AllowlistRedirectHandler().redirect_request(
                    req, None, 302, "Found", {},
                    "https://a.espncdn.com/i/y.png")
        finally:
            fs.time.monotonic = real_monotonic
            fs._redirect_state.state = None


class TestRedirectAllowlist(unittest.TestCase):
    def setUp(self):
        self.req = urllib.request.Request("https://a.espncdn.com/i/x.png")
        self.handler = fs._AllowlistRedirectHandler()

    def tearDown(self):
        fs._redirect_state.state = None

    def redirect(self, newurl, hosts=None, hops=0):
        fs._redirect_state.state = {
            "hosts": hosts or fs.LOGO_HOSTS, "hops": hops, "deadline": None}
        return self.handler.redirect_request(
            self.req, None, 302, "Found", {}, newurl)

    def test_redirect_to_non_approved_host_is_refused(self):
        with self.assertRaises(fs.BlockedURL):
            self.redirect("https://evil.example/logo.png")

    def test_redirect_to_http_is_refused(self):
        with self.assertRaises(fs.BlockedURL):
            self.redirect("http://a.espncdn.com/i/y.png")

    def test_redirect_past_the_hop_limit_is_refused(self):
        with self.assertRaises(fs.BlockedURL):
            self.redirect("https://a.espncdn.com/i/y.png",
                          hops=fs.MAX_REDIRECTS)

    def test_approved_redirect_is_followed(self):
        moved = self.redirect("https://a.espncdn.com/i/y.png")
        self.assertEqual(moved.full_url, "https://a.espncdn.com/i/y.png")


class TestOutputCap(unittest.TestCase):
    def test_helper_output_over_the_cap_is_replaced_with_an_error(self):
        payload = {"news": [{"headline": "x" * 5000}]}
        out = fs.capped_json(payload, max_bytes=200)
        self.assertLessEqual(len(out.encode("utf-8")), 200)
        self.assertEqual(json.loads(out)["error"], "output-too-large")

    def test_a_guard_error_reaches_the_payload(self):
        real_fetch = fs.http_get_json
        real_news = fs.fetch_news
        fs.http_get_json = lambda url: (_ for _ in ()).throw(
            fs.ResponseTooLarge("response too large (limit 10 bytes)"))
        fs.fetch_news = lambda league, limit=5: []
        try:
            out = fs.scoreboard_payload("inter", "soccer/ita.1")
        finally:
            fs.http_get_json = real_fetch
            fs.fetch_news = real_news
        self.assertIn("too large", out["error"])


class TestLogoAllowlist(unittest.TestCase):
    def test_non_approved_origin_is_never_requested(self):
        for url in ("https://evil.example/a.png",
                    "http://a.espncdn.com/a.png",
                    "https://a.espncdn.com.evil.example/a.png",
                    "file:///etc/passwd",
                    "data:image/png;base64,AAAA"):
            self.assertEqual(fs.approved_logo(url), "", url)
        self.assertEqual(fs.approved_logo("https://a.espncdn.com/i/a.png"),
                         "https://a.espncdn.com/i/a.png")

    def test_payload_logo_from_the_wrong_host_is_dropped(self):
        event = {"id": "1", "date": "2026-10-25T18:00Z",
                 "status": {"displayClock": "1'",
                            "type": {"state": "in", "detail": "1'",
                                     "shortDetail": "1'"}},
                 "competitions": [{"competitors": [
                     {"homeAway": "home", "score": "1",
                      "team": {"id": "1", "displayName": "A",
                               "abbreviation": "A",
                               "logo": "https://evil.example/a.png"}},
                     {"homeAway": "away", "score": "0",
                      "team": {"id": "2", "displayName": "B",
                               "abbreviation": "B",
                               "logo": "https://a.espncdn.com/i/b.png"}}]}]}
        match = fs.normalize_event("soccer/ita.1", event)
        self.assertEqual(match["home"]["logo"], "")
        self.assertEqual(match["away"]["logo"],
                         "https://a.espncdn.com/i/b.png")

    def test_cache_entry_from_the_wrong_host_is_dropped(self):
        team = fs.safe_team({"id": "1", "label": "X",
                             "league": "soccer/ita.1",
                             "logo": "https://evil.example/x.png",
                             "tokens": ["x"]})
        self.assertEqual(team["logo"], "")

    def test_http_get_bytes_refuses_an_unapproved_host_before_opening(self):
        real = fs.urllib.request.urlopen

        def explode(*args, **kwargs):
            raise AssertionError("a request was made to an unapproved host")

        fs.urllib.request.urlopen = explode
        try:
            with self.assertRaises(fs.BlockedURL):
                fs.http_get_bytes("https://evil.example/a.png")
        finally:
            fs.urllib.request.urlopen = real


class TestPanelGuards(unittest.TestCase):
    """Source-level guards: the behaviour lives in bindings, not in Python."""

    @classmethod
    def setUpClass(cls):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", "Panel.qml")
        with open(path, encoding="utf-8") as fh:
            cls.qml = fh.read()

    def test_every_logo_source_is_allowlist_gated(self):
        logo_sources = [line.strip() for line in self.qml.splitlines()
                        if "source:" in line and "logo" in line]
        self.assertTrue(logo_sources)
        for line in logo_sources:
            self.assertIn("approvedLogoSource", line, line)

    def test_logo_gate_requires_open_panel(self):
        self.assertIn('if (!root.opened) return ""', self.qml)

    def test_close_cancels_inflight_logo_requests(self):
        self.assertIn("onOpenedChanged: if (!root.opened) root.logoEpoch++",
                      self.qml)

    def test_helper_output_is_capped_in_qml_too(self):
        self.assertIn("maxHelperOutputChars", self.qml)
        self.assertIn("boardByteGuard", self.qml)
        self.assertIn("boardProc.signal(9)", self.qml)


if __name__ == "__main__":
    unittest.main()
