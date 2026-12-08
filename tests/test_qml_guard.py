"""Behaviour tests for the QML logo policy, under a real headless Quickshell.

Logos are proxied: QML must never hand a remote URL to Image. This harness
runs the real LogoCache component against a slow stub helper so the host
lookalikes, the panel-closed rule and close cancellation are exercised as
behaviour, not asserted from source text.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fetch_scores as fs

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
QUICKSHELL = shutil.which("quickshell")


class QmlTestCase(unittest.TestCase):
    def run_harness(self, harness_source, copied_files):
        with tempfile.TemporaryDirectory() as tmp:
            for source, name in copied_files:
                shutil.copy2(os.path.join(ROOT, source),
                             os.path.join(tmp, name))
            harness = os.path.join(tmp, "harness.qml")
            with open(harness, "w", encoding="utf-8") as fh:
                fh.write(harness_source)
            env = dict(os.environ)
            env["QT_QPA_PLATFORM"] = "offscreen"
            env.pop("WAYLAND_DISPLAY", None)
            proc = subprocess.Popen(
                [QUICKSHELL, "-p", harness], cwd=tmp, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                output, _ = proc.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                output, _ = proc.communicate()
            return output


@unittest.skipUnless(QUICKSHELL, "quickshell is not installed")
class TestLogoCachePolicy(QmlTestCase):
    def test_lookalikes_panel_closed_and_cancellation(self):
        with tempfile.TemporaryDirectory() as stubdir:
            stub = os.path.join(stubdir, "slow-helper.py")
            with open(stub, "w", encoding="utf-8") as fh:
                fh.write(
                    "import json, time\n"
                    "time.sleep(5)\n"
                    "print(json.dumps({'url': '', 'path': '/tmp/fake.img',"
                    " 'error': ''}))\n")
            harness = r'''
import QtQuick
import Quickshell

Scope {
  id: root
  property string stub: %s
  LogoCache {
    id: cache
    helperPath: root.stub
    panelOpen: false
  }
  Timer {
    id: check
    interval: 400
    repeat: false
    onTriggered: {
      console.log("BUSY_BEFORE", cache.busy, cache.queue.length)
      cache.panelOpen = false
      console.log("ACTIVE_CLEARED", cache.activeUrl === "")
      after.start()
    }
  }
  Timer {
    id: after
    interval: 800
    repeat: false
    onTriggered: {
      console.log("BUSY_AFTER", cache.busy, cache.queue.length)
      Qt.quit()
    }
  }
  Component.onCompleted: {
    var good = "https://a.espncdn.com/i/teamlogos/500/103.png"
    console.log("HOST_GOOD", cache.approvedHost(good))
    console.log("HOST_PORT", cache.approvedHost("https://a.espncdn.com:8443/x.png"))
    console.log("HOST_USER", cache.approvedHost("https://a.espncdn.com@evil.example/x.png"))
    console.log("HOST_USER_PORT", cache.approvedHost("https://a.espncdn.com:443@evil.example/x.png"))
    console.log("HOST_SUFFIX", cache.approvedHost("https://a.espncdn.com.evil.example/x.png"))
    console.log("HOST_PATH", cache.approvedHost("https://evil.example/a.espncdn.com/x.png"))
    var bad = "https://a.espncdn.com.evil.example/x.png"
    console.log("BAD_SOURCE", cache.source(bad, true) === "" && !cache.busy)
    console.log("CLOSED_PANEL", cache.wouldRequest(good, false))
    console.log("CLOSED_BAR", cache.wouldRequest(good, true))
    cache.panelOpen = true
    console.log("OPEN_PANEL", cache.wouldRequest(good, false))
    cache.source(good, false)
    check.start()
  }
}
''' % json.dumps(stub)
            output = self.run_harness(
                harness, [("LogoCache.qml", "LogoCache.qml")])
        checks = {}
        for line in output.splitlines():
            match = re.search(r"(HOST_GOOD|HOST_PORT|HOST_USER|HOST_USER_PORT|"
                              r"HOST_SUFFIX|HOST_PATH|BAD_SOURCE|"
                              r"CLOSED_PANEL|CLOSED_BAR|OPEN_PANEL|"
                              r"BUSY_BEFORE|ACTIVE_CLEARED|BUSY_AFTER) (.*)$",
                              line)
            if match:
                checks[match.group(1)] = match.group(2).strip()
        self.assertEqual(checks.get("HOST_GOOD"), "true", output[-3000:])
        self.assertEqual(checks.get("HOST_PORT"), "false", output[-3000:])
        self.assertEqual(checks.get("HOST_USER"), "false", output[-3000:])
        self.assertEqual(checks.get("HOST_USER_PORT"), "false", output[-3000:])
        self.assertEqual(checks.get("HOST_SUFFIX"), "false", output[-3000:])
        self.assertEqual(checks.get("HOST_PATH"), "false", output[-3000:])
        self.assertEqual(checks.get("BAD_SOURCE"), "true", output[-3000:])
        self.assertEqual(checks.get("CLOSED_PANEL"), "false", output[-3000:])
        self.assertEqual(checks.get("CLOSED_BAR"), "true", output[-3000:])
        self.assertEqual(checks.get("OPEN_PANEL"), "true", output[-3000:])
        self.assertEqual(checks.get("BUSY_BEFORE"), "true 0", output[-3000:])
        self.assertEqual(checks.get("ACTIVE_CLEARED"), "true", output[-3000:])
        self.assertEqual(checks.get("BUSY_AFTER"), "false 0", output[-3000:])

    def test_cached_is_a_query_not_a_fetch(self):
        # The fix for the visible-property binding loop: a binding may read the
        # cache, and reading it must not enqueue. If cached() enqueued, the
        # queue would grow on every evaluation (the loop) instead of staying 0.
        harness = r'''
import QtQuick
import Quickshell

Scope {
  id: root
  property string good: "https://a.espncdn.com/i/teamlogos/500/103.png"
  property string bad: "https://a.espncdn.com.evil.example/x.png"
  LogoCache {
    id: cache
    helperPath: "/nonexistent-live-scores-helper.py"
    panelOpen: true
  }
  Item {
    id: probe
    property bool vis: cache.cached(root.good, true) !== ""
    property string src: cache.cached(root.good, true)
  }
  Timer {
    id: settled
    interval: 250
    repeat: false
    onTriggered: {
      console.log("HIT", probe.vis, probe.src)
      console.log("QUEUE_AFTER", cache.queue.length, cache.activeUrl === "", cache.busy)
      Qt.quit()
    }
  }
  Component.onCompleted: {
    console.log("EMPTY", probe.vis, probe.src === "")
    console.log("QUEUE_FIRST", cache.queue.length, cache.activeUrl === "", cache.busy)
    console.log("CLOSED", cache.cached(root.good, false) === "")
    console.log("LOOKALIKE", cache.cached(root.bad, true) === "")
    var next = {}
    next[root.good] = "file:///tmp/logo.png"
    cache.sources = next
    settled.start()
  }
}
'''
        output = self.run_harness(harness, [("LogoCache.qml", "LogoCache.qml")])
        checks = {}
        for line in output.splitlines():
            match = re.search(r"(EMPTY|QUEUE_FIRST|CLOSED|LOOKALIKE|HIT|QUEUE_AFTER) (.*)$", line)
            if match:
                checks[match.group(1)] = match.group(2).strip()
        self.assertEqual(checks.get("EMPTY"), "false true", output[-3000:])
        self.assertEqual(checks.get("QUEUE_FIRST"), "0 true false", output[-3000:])
        self.assertEqual(checks.get("CLOSED"), "true", output[-3000:])
        self.assertEqual(checks.get("LOOKALIKE"), "true", output[-3000:])
        self.assertEqual(checks.get("HIT"), "true file:///tmp/logo.png", output[-3000:])
        self.assertEqual(checks.get("QUEUE_AFTER"), "0 true false", output[-3000:])

    def test_open_prunes_the_logo_cache(self):
        path = os.path.join(ROOT, "LogoCache.qml")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("--prune-logos", text)
        self.assertIn("if (cache.panelOpen) cache.pruneCache()", text)

    def test_qml_logo_hosts_match_the_python_allowlist(self):
        path = os.path.join(ROOT, "LogoCache.qml")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        match = re.search(r"allowedHosts:\s*\[([^\]]*)\]", text)
        self.assertIsNotNone(match)
        hosts = set(re.findall(r'"([^"]+)"', match.group(1)))
        self.assertEqual(hosts, set(fs.LOGO_HOSTS))


if __name__ == "__main__":
    unittest.main()
