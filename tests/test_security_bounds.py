"""Guard tests for the 1.6.2 hardening.

Every test here fails on 1.6.1: that code read whole responses, had no total
deadline, followed any redirect, accepted any https logo and buffered helper
stdout without a cap.
"""
import json
import os
import stat
import sys
import threading
import tempfile
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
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

    def test_chunked_drip_hits_deadline_watchdog(self):
        # A chunked body makes CPython's read1 read the chunk-size line with
        # fp.readline(); a drip can keep every socket read under an idle
        # timeout and never return to the deadline checker. The watchdog must
        # shut the socket down at the wall-clock deadline; this read1 hides
        # the per-read timeout to prove it is the watchdog that fires.
        import socket as socketmod

        left, right = socketmod.socketpair()

        class FakeRaw:
            _sock = left

        class FakeFp:
            raw = FakeRaw()

        class ChunkedDrip:
            headers = {"Transfer-Encoding": "chunked"}
            chunked = True
            fp = FakeFp()

            def read1(self, n):
                left.settimeout(None)
                return left.recv(1)

            def close(self):
                pass

        def release_if_watchdog_missing():
            # Keep the test from hanging forever if the watchdog is deleted;
            # with the guard in place the watchdog fires long before this.
            time.sleep(3.0)
            try:
                right.close()
            except Exception:
                pass

        threading.Thread(target=release_if_watchdog_missing,
                         daemon=True).start()
        start = time.monotonic()
        try:
            with self.assertRaises(fs.FetchDeadline):
                fs.read_capped(ChunkedDrip(), 65536,
                               time.monotonic() + 0.15)
        finally:
            left.close()
            right.close()
        self.assertLess(time.monotonic() - start, 0.6,
                        "chunked drip outlived the watchdog")

    def test_chunked_body_is_read_when_it_does_not_drip(self):
        class ChunkedBody:
            headers = {"Transfer-Encoding": "chunked"}
            chunked = True

            def __init__(self):
                self.chunks = [b'{"ok": true}', b""]

            def read1(self, n):
                return self.chunks.pop(0)

            def close(self):
                pass

        real = fs.urllib.request.urlopen
        fs.urllib.request.urlopen = lambda req, timeout=None: ChunkedBody()
        try:
            self.assertEqual(
                fs.http_get_json(
                    "https://site.api.espn.com/apis/site/v2/sports/"
                    "soccer/ita.1/scoreboard", tries=1),
                {"ok": True})
        finally:
            fs.urllib.request.urlopen = real

    def test_watchdog_holds_the_socket_the_read_blocks_on(self):
        import socket as socketmod

        left, right = socketmod.socketpair()

        class FakeRaw:
            _sock = left

        class FakeFp:
            raw = FakeRaw()

        class Blocking:
            headers = {}
            fp = FakeFp()

            def read1(self, n):
                left.settimeout(None)
                return left.recv(1)

        resp = Blocking()
        self.assertIs(fs._socket_for(resp), left,
                      "watchdog would not hold the socket the read blocks on")
        timer, state = fs._arm_watchdog(resp, time.monotonic() + 0.08)
        timer.join(1.0)
        try:
            self.assertTrue(state["fired"])
            self.assertEqual(left.fileno(), -1,
                             "the watchdog did not close the read socket")
        finally:
            left.close()
            right.close()

    def test_watchdog_is_cancelled_on_every_exit_path(self):
        class FakeWatchdog:
            def __init__(self):
                self.cancelled = 0

            def cancel(self):
                self.cancelled += 1

        class OneChunk:
            headers = {}

            def __init__(self, chunks):
                self.chunks = list(chunks)

            def read1(self, n):
                if not self.chunks:
                    return b""
                item = self.chunks.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item

        real_arm = fs._arm_watchdog
        for scenario, response, expected in (
                ("normal", OneChunk([b"{}"]), None),
                ("oversized", OneChunk([b"x" * 64]), fs.ResponseTooLarge),
                ("read-error", OneChunk([RuntimeError("boom")]), RuntimeError)):
            watchdog = FakeWatchdog()
            fs._arm_watchdog = lambda resp, deadline, w=watchdog: (
                w, {"fired": False})
            try:
                if expected is None:
                    fs.read_capped(response, 16, time.monotonic() + 1)
                else:
                    with self.assertRaises(expected):
                        fs.read_capped(response, 16, time.monotonic() + 1)
            finally:
                fs._arm_watchdog = real_arm
            self.assertEqual(watchdog.cancelled, 1,
                             "%s did not cancel the watchdog" % scenario)

    def test_late_dns_result_is_closed_and_never_used(self):
        gate = threading.Event()
        late = {"closed": False}

        class LateResponse:
            def close(self):
                late["closed"] = True

        def stalled_then_late(req, timeout=None):
            gate.wait(2.0)
            return LateResponse()

        real = fs.urllib.request.urlopen
        fs.urllib.request.urlopen = stalled_then_late
        try:
            with self.assertRaises(fs.FetchDeadline):
                fs._open_with_deadline(
                    urllib.request.Request(
                        "https://site.api.espn.com/apis/site/v2/sports/"),
                    time.monotonic() + 0.08)
            gate.set()
            for _ in range(100):
                if late["closed"]:
                    break
                time.sleep(0.01)
        finally:
            fs.urllib.request.urlopen = real
        self.assertTrue(late["closed"],
                        "the late response was neither returned nor closed")

    def test_stalled_dns_hits_deadline(self):
        real = fs.urllib.request.urlopen

        def stalled(req, timeout=None):
            time.sleep(0.5)
            raise OSError("resolver stalled")

        fs.urllib.request.urlopen = stalled
        start = time.monotonic()
        try:
            with self.assertRaises(fs.FetchDeadline):
                fs._open_with_deadline(
                    urllib.request.Request(
                        "https://site.api.espn.com/apis/site/v2/sports/"),
                    time.monotonic() + 0.08)
        finally:
            fs.urllib.request.urlopen = real
        self.assertLess(time.monotonic() - start, 0.4,
                        "urlopen/DNS stall outlived the deadline")

    def test_drip_read_hits_deadline_mid_stream(self):
        # read1 returns one byte per call: the old single read(65536) would
        # have blocked until 64 KiB or EOF, ignoring the deadline entirely.
        clock = [0.0]
        real_monotonic = fs.time.monotonic
        sent = []

        class Drip:
            def read1(self, n):
                clock[0] += 2.0
                sent.append(1)
                return b"x"

        try:
            fs.time.monotonic = lambda: clock[0]
            with self.assertRaises(fs.FetchDeadline):
                fs.read_capped(Drip(), 65536, deadline_at=5.0)
        finally:
            fs.time.monotonic = real_monotonic
        self.assertLess(len(sent), 10, "read kept going past the deadline")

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

    def test_a_board_guard_error_reaches_the_payload(self):
        real_fetch = fs.http_get_json
        real_news = fs.fetch_news
        fs.http_get_json = lambda url: (_ for _ in ()).throw(
            fs.ResponseTooLarge("response too large (limit 10 bytes)"))
        fs.fetch_news = lambda league, limit=5, errors=None: []
        try:
            out = fs.scoreboard_payload("inter", "soccer/ita.1")
        finally:
            fs.http_get_json = real_fetch
            fs.fetch_news = real_news
        self.assertIn("too large", out["error"])

    def test_a_news_guard_error_reaches_the_payload(self):
        real_fetch = fs.http_get_json

        def guarded(url):
            if "/news" in url:
                raise fs.ResponseTooLarge("news too large (limit 10 bytes)")
            return {"events": []}

        fs.http_get_json = guarded
        try:
            out = fs.scoreboard_payload("inter", "soccer/ita.1")
        finally:
            fs.http_get_json = real_fetch
        self.assertIn("news too large", out["error"])


class TestLogoAllowlist(unittest.TestCase):
    def test_non_approved_origin_is_never_requested(self):
        for url in ("https://evil.example/a.png",
                    "http://a.espncdn.com/a.png",
                    "https://a.espncdn.com.evil.example/a.png",
                    "https://a.espncdn.com:8443/a.png",
                    "https://a.espncdn.com@evil.example/a.png",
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

    def test_logo_cache_prunes_old_and_extra_files_on_open(self):
        real_dir = fs.logo_cache_dir
        with tempfile.TemporaryDirectory() as tmp:
            fs.logo_cache_dir = lambda: tmp
            try:
                names = []
                for i in range(4):
                    name = ("%064x" % i) + ".img"
                    path = os.path.join(tmp, name)
                    with open(path, "wb") as fh:
                        fh.write(b"x")
                    os.utime(path, (1000 + i, 1000 + i))
                    names.append(name)
                with open(os.path.join(tmp, "keep-me.txt"), "w") as fh:
                    fh.write("unrelated")
                result = fs.prune_logo_cache(max_files=2,
                                             max_age_seconds=10 ** 12)
                left = set(os.listdir(tmp))
            finally:
                fs.logo_cache_dir = real_dir
        self.assertEqual(result["error"], "")
        self.assertEqual(result["removed"], 2)
        self.assertIn("keep-me.txt", left)
        self.assertEqual(len([n for n in left if n.endswith(".img")]), 2)

    def test_logo_proxy_writes_validated_bytes_then_reuses_the_cache(self):
        real_bytes = fs.http_get_bytes
        real_dir = fs.logo_cache_dir
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            fs.logo_cache_dir = lambda: tmp
            fs.http_get_bytes = lambda url, **kwargs: (
                calls.append(url), b"PNGDATA")[1]
            try:
                path = fs.fetch_logo_to_cache(
                    "https://a.espncdn.com/i/teamlogos/500/103.png")
                with open(path, "rb") as fh:
                    self.assertEqual(fh.read(), b"PNGDATA")
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(os.stat(tmp).st_mode), 0o700)
                self.assertRegex(os.path.basename(path),
                                 r"^[0-9a-f]{64}\.img$")
                again = fs.fetch_logo_to_cache(
                    "https://a.espncdn.com/i/teamlogos/500/103.png")
                self.assertEqual(again, path)
            finally:
                fs.http_get_bytes = real_bytes
                fs.logo_cache_dir = real_dir
        self.assertEqual(len(calls), 1, "a cached logo was fetched again")

    def test_logo_proxy_refuses_an_unapproved_url_before_fetching(self):
        real_bytes = fs.http_get_bytes
        fs.http_get_bytes = lambda *a, **k: self.fail("logo bytes were fetched")
        try:
            with self.assertRaises(fs.BlockedURL):
                fs.fetch_logo_to_cache("https://evil.example/a.png")
        finally:
            fs.http_get_bytes = real_bytes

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

    def test_panel_logo_sources_are_gated_but_bar_sources_are_not(self):
        logo_sources = [line.strip() for line in self.qml.splitlines()
                        if "source:" in line and "logo" in line]
        self.assertTrue(logo_sources)
        bar = [line for line in logo_sources if ", true)" in line]
        panel = [line for line in logo_sources if ", true)" not in line]
        self.assertEqual(len(bar), 2, bar)
        self.assertEqual(len(panel), 5, panel)
        for line in logo_sources:
            self.assertIn("root.approvedLogoSource", line, line)

    def test_logo_rule_is_one_shared_function(self):
        self.assertIn("function approvedLogoSource(url, allowWhileClosed)", self.qml)
        self.assertIn('if (!logoCache.approvedHost(url)) return ""', self.qml)
        self.assertNotIn("barLogoSource", self.qml)
        self.assertNotIn("logoHosts", self.qml)

    def test_helper_output_is_capped_in_qml_too(self):
        # No unfireable QML byte guard: the helper cap is the bound, plus the
        # post-hoc slice before JSON.parse.
        self.assertIn("maxHelperOutputChars", self.qml)
        self.assertNotIn("OutputGuard", self.qml)
        self.assertIn('waitForEnd: true', self.qml)
        self.assertIn("JSON.parse(raw", self.qml)


if __name__ == "__main__":
    unittest.main()
