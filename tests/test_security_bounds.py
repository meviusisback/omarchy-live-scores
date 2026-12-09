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
        self.real_open = fs._open_url

    def tearDown(self):
        fs._open_url = self.real_open

    def test_oversized_response_aborts_before_full_read(self):
        body = [b"x" * 1024 for _ in range(8)]  # 8 KiB, cap set to 1 KiB
        resp = ChunkedResponse(body)
        real_cap = fs.MAX_RESPONSE_BYTES
        fs.MAX_RESPONSE_BYTES = 1024
        fs._open_url = lambda req, timeout=None, opener=None: resp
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

        real = fs._open_url
        fs._open_url = lambda req, timeout=None, opener=None: ChunkedBody()
        try:
            self.assertEqual(
                fs.http_get_json(
                    "https://site.api.espn.com/apis/site/v2/sports/"
                    "soccer/ita.1/scoreboard", tries=1),
                {"ok": True})
        finally:
            fs._open_url = real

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

        def stalled_then_late(req, timeout=None, opener=None):
            gate.wait(2.0)
            return LateResponse()

        real = fs._open_url
        fs._open_url = stalled_then_late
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
            fs._open_url = real
        self.assertTrue(late["closed"],
                        "the late response was neither returned nor closed")

    def test_stalled_dns_hits_deadline(self):
        real = fs._open_url

        def stalled(req, timeout=None, opener=None):
            time.sleep(0.5)
            raise OSError("resolver stalled")

        fs._open_url = stalled
        start = time.monotonic()
        try:
            with self.assertRaises(fs.FetchDeadline):
                fs._open_with_deadline(
                    urllib.request.Request(
                        "https://site.api.espn.com/apis/site/v2/sports/"),
                    time.monotonic() + 0.08)
        finally:
            fs._open_url = real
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

        fs._open_url = lambda req, timeout=None, opener=None: Slow()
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

        def opener(req, timeout=None, opener=None):
            calls.append(timeout)
            clock[0] += 4.0
            raise urllib.error.URLError("down")

        try:
            fs.time.monotonic = lambda: clock[0]
            fs.time.sleep = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
            fs.FETCH_DEADLINE = 5.0
            fs._open_url = opener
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
        policy = fs._RedirectPolicy(fs.LOGO_HOSTS, 5.0)
        handler = fs._AllowlistRedirectHandler(policy)
        try:
            fs.time.monotonic = lambda: clock[0]
            with self.assertRaises(fs.FetchDeadline):
                handler.redirect_request(
                    req, None, 302, "Found", {},
                    "https://a.espncdn.com/i/y.png")
        finally:
            fs.time.monotonic = real_monotonic


class TestRedirectAllowlist(unittest.TestCase):
    def setUp(self):
        self.req = urllib.request.Request("https://a.espncdn.com/i/x.png")
        self.policy = fs._RedirectPolicy(fs.LOGO_HOSTS, None)
        self.handler = fs._AllowlistRedirectHandler(self.policy)

    def redirect(self, newurl, hosts=None, hops=0):
        self.policy.hosts = frozenset(hosts or fs.LOGO_HOSTS)
        self.policy.hops = hops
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


class OpenedResponse:
    """The minimum `_open_with_deadline` needs from a response."""

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class TestWorkerRedirectPolicy(unittest.TestCase):
    """The redirect rules must be enforced by the opener inside the worker.

    A policy set in the caller thread used to be invisible to the thread that
    actually opened the URL, so every test here probes the handler only after
    `_open_with_deadline` has handed it to its worker.
    """

    def setUp(self):
        self.real_open = fs._open_url
        self.request = urllib.request.Request("https://a.espncdn.com/i/x.png")

    def tearDown(self):
        fs._open_url = self.real_open

    def policy(self, seconds=5.0):
        return fs._RedirectPolicy(fs.LOGO_HOSTS,
                                  time.monotonic() + seconds)

    def test_worker_opener_refuses_a_non_allowlisted_redirect(self):
        seen = {}

        def worker_open(req, timeout=None, opener=None):
            seen["thread"] = threading.get_ident()
            handler = fs._worker_redirect_handler(opener)
            seen["hosts"] = handler.policy.hosts
            with self.assertRaises(fs.BlockedURL):
                handler.redirect_request(
                    req, None, 302, "Found", {},
                    "https://evil.example/logo.png")
            return OpenedResponse()

        fs._open_url = worker_open
        resp = fs._open_with_deadline(
            self.request, time.monotonic() + 5, self.policy())
        resp.close()
        self.assertNotEqual(seen["thread"], threading.get_ident(),
                            "the redirect check did not run in the worker")
        self.assertEqual(seen["hosts"], fs.LOGO_HOSTS)

    def test_worker_opener_refuses_an_over_limit_hop_chain(self):
        seen = {}

        def worker_open(req, timeout=None, opener=None):
            handler = fs._worker_redirect_handler(opener)
            allowed = "https://a.espncdn.com/i/y.png"
            for _ in range(fs.MAX_REDIRECTS):
                handler.redirect_request(
                    req, None, 302, "Found", {}, allowed)
            with self.assertRaises(fs.BlockedURL):
                handler.redirect_request(
                    req, None, 302, "Found", {}, allowed)
            seen["hops"] = handler.policy.hops
            return OpenedResponse()

        fs._open_url = worker_open
        resp = fs._open_with_deadline(
            self.request, time.monotonic() + 5, self.policy())
        resp.close()
        self.assertEqual(seen["hops"], fs.MAX_REDIRECTS + 1,
                         "the worker did not count the whole hop chain")

    def test_worker_opener_refuses_an_expired_deadline(self):
        seen = {}

        def worker_open(req, timeout=None, opener=None):
            handler = fs._worker_redirect_handler(opener)
            time.sleep(0.06)
            with self.assertRaises(fs.FetchDeadline):
                handler.redirect_request(
                    req, None, 302, "Found", {},
                    "https://a.espncdn.com/i/y.png")
            seen["deadline"] = handler.policy.deadline_at
            return OpenedResponse()

        fs._open_url = worker_open
        policy = self.policy(0.02)
        # The outer join deadline is later than the policy's: the redirect is
        # refused because the policy deadline expired, not because the caller
        # gave up before the worker started.
        resp = fs._open_with_deadline(
            self.request, time.monotonic() + 1.0, policy)
        resp.close()
        self.assertEqual(seen["deadline"], policy.deadline_at)

    def test_worker_refuses_an_opener_without_the_policy(self):
        real_build = fs.urllib.request.build_opener
        fs.urllib.request.build_opener = (
            lambda *handlers: urllib.request.OpenerDirector())
        fs._open_url = lambda req, timeout=None, opener=None: OpenedResponse()
        try:
            with self.assertRaises(fs.FetchError):
                fs._open_with_deadline(
                    self.request, time.monotonic() + 5, self.policy())
        finally:
            fs.urllib.request.build_opener = real_build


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
            root = os.path.join(tmp, "omarchy-live-scores")
            cache = os.path.join(root, "logos")
            os.mkdir(root, 0o700)
            os.mkdir(cache, 0o700)
            fs.logo_cache_dir = lambda: cache
            try:
                names = []
                for i in range(4):
                    name = ("%064x" % i) + ".img"
                    path = os.path.join(cache, name)
                    with open(path, "wb") as fh:
                        fh.write(b"x")
                    os.utime(path, (1000 + i, 1000 + i))
                    names.append(name)
                with open(os.path.join(cache, "keep-me.txt"), "w") as fh:
                    fh.write("unrelated")
                result = fs.prune_logo_cache(max_files=2,
                                             max_age_seconds=10 ** 12)
                left = set(os.listdir(cache))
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
            root = os.path.join(tmp, "omarchy-live-scores")
            cache = os.path.join(root, "logos")
            os.mkdir(root, 0o700)
            os.mkdir(cache, 0o700)
            fs.logo_cache_dir = lambda: cache
            fs.http_get_bytes = lambda url, **kwargs: (
                calls.append(url), b"PNGDATA")[1]
            try:
                path = fs.fetch_logo_to_cache(
                    "https://a.espncdn.com/i/teamlogos/500/103.png")
                with open(path, "rb") as fh:
                    self.assertEqual(fh.read(), b"PNGDATA")
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(os.stat(cache).st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(os.stat(root).st_mode), 0o700)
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
        real = fs._open_url

        def explode(*args, **kwargs):
            raise AssertionError("a request was made to an unapproved host")

        fs._open_url = explode
        try:
            with self.assertRaises(fs.BlockedURL):
                fs.http_get_bytes("https://evil.example/a.png")
        finally:
            fs._open_url = real


class TestCacheDirectoryHold(unittest.TestCase):
    """The logo cache directory must be pinned, not re-resolved by path."""

    def setUp(self):
        self.real_dir = fs.logo_cache_dir
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "plugin-cache")
        os.mkdir(self.root, 0o700)
        self.cache = os.path.join(self.root, "logos")

    def tearDown(self):
        fs.logo_cache_dir = self.real_dir
        self.tmp.cleanup()

    def make_victim(self):
        victim = os.path.join(self.tmp.name, "victim")
        os.mkdir(victim, 0o755)
        os.chmod(victim, 0o755)
        return victim

    def old_logo(self, directory, name=None):
        name = name or ("%064x" % 7) + ".img"
        path = os.path.join(directory, name)
        with open(path, "wb") as fh:
            fh.write(b"x")
        os.utime(path, (1000, 1000))
        return name

    def test_prune_refuses_a_cache_directory_that_is_a_symlink(self):
        victim = self.make_victim()
        name = self.old_logo(victim)
        os.symlink(victim, self.cache)
        fs.logo_cache_dir = lambda: self.cache

        result = fs.prune_logo_cache(max_files=1, max_age_seconds=0)

        self.assertNotEqual(result["error"], "",
                            "a symlinked cache directory was not refused")
        self.assertIn("cache", result["error"].lower())
        self.assertEqual(stat.S_IMODE(os.stat(victim).st_mode), 0o755,
                         "the chmod followed the symlink into the victim")
        self.assertTrue(os.path.exists(os.path.join(victim, name)),
                        "the prune deleted a file outside the plugin root")

    def test_app_specific_root_that_is_a_symlink_is_refused(self):
        victim = self.make_victim()
        victim_cache = os.path.join(victim, "logos")
        os.mkdir(victim_cache, 0o755)
        name = self.old_logo(victim_cache)
        os.rmdir(self.root)
        os.symlink(victim, self.root)
        fs.logo_cache_dir = lambda: self.cache

        result = fs.prune_logo_cache(max_files=1, max_age_seconds=0)

        self.assertNotEqual(result["error"], "",
                            "a symlinked app-specific root was not refused")
        self.assertEqual(stat.S_IMODE(os.stat(victim_cache).st_mode), 0o755,
                         "the chmod followed the app-specific symlink")
        self.assertTrue(os.path.exists(os.path.join(victim_cache, name)),
                        "the prune deleted through the app-specific symlink")

        real_bytes = fs.http_get_bytes
        fs.http_get_bytes = lambda url, **kwargs: b"PNGDATA"
        try:
            with self.assertRaises(fs.CacheDirRefused):
                fs.fetch_logo_to_cache(
                    "https://a.espncdn.com/i/teamlogos/500/103.png")
        finally:
            fs.http_get_bytes = real_bytes
        self.assertEqual(stat.S_IMODE(os.stat(victim_cache).st_mode), 0o755,
                         "the chmod followed the app-specific symlink")

    def test_app_specific_root_swapped_before_prune_deletes_nothing(self):
        victim = self.make_victim()
        victim_cache = os.path.join(victim, "logos")
        os.mkdir(victim_cache, 0o700)
        os.mkdir(self.cache, 0o700)
        name = self.old_logo(self.cache)
        self.old_logo(victim_cache, name)
        fs.logo_cache_dir = lambda: self.cache
        real_unlink = os.unlink
        moved = self.root + "-moved"
        swapped = {"done": False}

        def swap_then_unlink(path, *args, **kwargs):
            if not swapped["done"]:
                swapped["done"] = True
                os.rename(self.root, moved)
                os.symlink(victim, self.root)
            return real_unlink(path, *args, **kwargs)

        os.unlink = swap_then_unlink
        try:
            result = fs.prune_logo_cache(max_files=1, max_age_seconds=0)
        finally:
            os.unlink = real_unlink
        self.assertTrue(swapped["done"], "the prune never unlinked")
        self.assertNotEqual(result["error"], "",
                            "a swapped app-specific root was not refused")
        self.assertTrue(os.path.exists(os.path.join(victim_cache, name)),
                        "the prune deleted through the swapped app root")

    def test_a_group_writable_app_level_is_refused(self):
        os.chmod(self.root, 0o775)
        fs.logo_cache_dir = lambda: self.cache
        real_bytes = fs.http_get_bytes
        fs.http_get_bytes = lambda url, **kwargs: b"PNGDATA"
        try:
            with self.assertRaises(fs.CacheDirRefused):
                fs.fetch_logo_to_cache(
                    "https://a.espncdn.com/i/teamlogos/500/103.png")
            result = fs.prune_logo_cache(max_files=1, max_age_seconds=0)
        finally:
            fs.http_get_bytes = real_bytes
        self.assertNotEqual(result["error"], "",
                            "a group-writable cache level was not refused")
        self.assertEqual(stat.S_IMODE(os.stat(self.root).st_mode), 0o775)
        self.assertFalse(os.path.exists(self.cache),
                         "the refused level was created or touched")

    def test_a_level_owned_by_another_user_is_refused(self):
        fs.logo_cache_dir = lambda: self.cache
        real_lstat = os.lstat
        target = os.path.abspath(self.root)

        def owned_by_someone_else(path, *args, **kwargs):
            info = real_lstat(path, *args, **kwargs)
            if os.path.abspath(path) == target:
                values = list(info)
                values[stat.ST_UID] = os.geteuid() + 1
                return os.stat_result(values)
            return info

        real_bytes = fs.http_get_bytes
        fs.http_get_bytes = lambda url, **kwargs: b"PNGDATA"
        os.lstat = owned_by_someone_else
        try:
            with self.assertRaises(fs.CacheDirRefused):
                fs.fetch_logo_to_cache(
                    "https://a.espncdn.com/i/teamlogos/500/103.png")
            result = fs.prune_logo_cache(max_files=1, max_age_seconds=0)
        finally:
            os.lstat = real_lstat
            fs.http_get_bytes = real_bytes
        self.assertNotEqual(result["error"], "",
                            "a cache level owned by another user was not "
                            "refused")
        self.assertFalse(os.path.exists(self.cache),
                         "the refused level was created or touched")

    def test_chmod_refuses_a_directory_swapped_after_the_check(self):
        victim = self.make_victim()
        os.mkdir(self.cache, 0o700)
        fs.logo_cache_dir = lambda: self.cache
        real_bytes = fs.http_get_bytes
        fs.http_get_bytes = lambda url, **kwargs: b"PNGDATA"
        real_fchmod = os.fchmod
        moved = self.cache + "-moved"
        swapped = {"done": False}

        def swap_then_fchmod(fd, mode):
            if not swapped["done"]:
                swapped["done"] = True
                os.rename(self.cache, moved)
                os.symlink(victim, self.cache)
            return real_fchmod(fd, mode)

        os.fchmod = swap_then_fchmod
        try:
            with self.assertRaises(fs.CacheDirRefused):
                fs.fetch_logo_to_cache(
                    "https://a.espncdn.com/i/teamlogos/500/103.png")
        finally:
            os.fchmod = real_fchmod
            fs.http_get_bytes = real_bytes
        self.assertTrue(swapped["done"], "the chmod never ran")
        self.assertEqual(stat.S_IMODE(os.stat(victim).st_mode), 0o755,
                         "the chmod landed on the symlink target")

    def test_prune_never_unlinks_outside_a_swapped_directory(self):
        victim = self.make_victim()
        os.mkdir(self.cache, 0o700)
        name = self.old_logo(self.cache)
        self.old_logo(victim, name)
        fs.logo_cache_dir = lambda: self.cache
        real_unlink = os.unlink
        moved = self.cache + "-moved"
        swapped = {"done": False}

        def swap_then_unlink(path, *args, **kwargs):
            if not swapped["done"]:
                swapped["done"] = True
                os.rename(self.cache, moved)
                os.symlink(victim, self.cache)
            return real_unlink(path, *args, **kwargs)

        os.unlink = swap_then_unlink
        try:
            result = fs.prune_logo_cache(max_files=1, max_age_seconds=0)
        finally:
            os.unlink = real_unlink
        self.assertTrue(swapped["done"], "the prune never unlinked")
        self.assertNotEqual(result["error"], "",
                            "a swapped cache directory was not refused")
        self.assertTrue(os.path.exists(os.path.join(victim, name)),
                        "the prune deleted a file outside the plugin root")

    def test_a_legitimate_cache_directory_still_chmods_and_prunes(self):
        os.chmod(self.root, 0o755)
        os.mkdir(self.cache, 0o755)
        name = self.old_logo(self.cache)
        fs.logo_cache_dir = lambda: self.cache
        real_bytes = fs.http_get_bytes
        fs.http_get_bytes = lambda url, **kwargs: b"PNGDATA"
        try:
            result = fs.prune_logo_cache(max_files=1, max_age_seconds=0)
            self.assertEqual(result["removed"], 1)
            self.assertEqual(result["error"], "")
            self.assertFalse(os.path.exists(os.path.join(self.cache, name)))
            path = fs.fetch_logo_to_cache(
                "https://a.espncdn.com/i/teamlogos/500/103.png")
            self.assertEqual(stat.S_IMODE(os.stat(self.cache).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        finally:
            fs.http_get_bytes = real_bytes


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
            self.assertIn("root.cachedLogoSource", line, line)

    def test_logo_rule_is_one_shared_function(self):
        # Two halves, one rule: cachedLogoSource is the only read (bindings),
        # requestLogo the only fetch (events).
        self.assertIn("function cachedLogoSource(url, allowWhileClosed)", self.qml)
        self.assertIn('if (!logoCache.approvedHost(url)) return ""', self.qml)
        self.assertIn("function requestLogo(url, allowWhileClosed)", self.qml)
        self.assertIn("logoCache.source(url, allowWhileClosed === true)", self.qml)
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
