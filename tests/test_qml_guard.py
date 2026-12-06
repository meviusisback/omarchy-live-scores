"""Behaviour tests for the QML guards, run under a real headless Quickshell.

The byte guard only works if the collector exposes live bytes (`waitForEnd:
false`) and the timer actually trips, so this starts a real Process that keeps
writing past the cap and asserts the guard fires while it is still running.
The logo cache is exercised against a slow stub helper so closing the panel
must really stop the fetch in flight.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, "..")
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
class TestQmlByteGuard(QmlTestCase):
    def test_guard_fires_on_a_real_spewing_process(self):
        harness = r'''
import QtQuick
import Quickshell
import Quickshell.Io

Scope {
  id: root
  property int cap: 65536
  Process {
    id: spewer
    command: ["python3", "-c",
              "import sys,time; time.sleep(1); sys.stdout.write('x'*200000); sys.stdout.flush(); time.sleep(8)"]
    running: true
    stdout: StdioCollector { id: out; waitForEnd: false }
  }
  OutputGuard {
    id: guard
    collector: out
    cap: root.cap
    Component.onCompleted: begin()
    onTripped: function(bytes) {
      console.log("GUARD_FIRED", bytes, spewer.running)
      spewer.running = false
      Qt.quit()
    }
  }
  Timer {
    interval: 9000
    running: true
    onTriggered: { console.log("HARNESS_TIMEOUT"); Qt.quit() }
  }
}
'''
        output = self.run_harness(harness, [("OutputGuard.qml", "OutputGuard.qml")])
        self.assertIn("GUARD_FIRED", output,
                      "the byte guard never fired:\n%s" % output[-2000:])
        match = re.search(r"GUARD_FIRED (\d+) (true|false)", output)
        self.assertIsNotNone(match, output[-2000:])
        self.assertGreater(int(match.group(1)), 65536)
        self.assertEqual(match.group(2), "true",
                         "the process had already exited when the guard fired")


@unittest.skipUnless(QUICKSHELL, "quickshell is not installed")
class TestLogoCachePolicy(QmlTestCase):
    def test_host_gate_port_userinfo_and_panel_closed_policy(self):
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
    console.log("HOST_SUFFIX", cache.approvedHost("https://a.espncdn.com.evil.example/x.png"))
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
            match = re.search(r"(HOST_GOOD|HOST_PORT|HOST_USER|HOST_SUFFIX|"
                              r"CLOSED_PANEL|CLOSED_BAR|OPEN_PANEL|"
                              r"BUSY_BEFORE|ACTIVE_CLEARED|BUSY_AFTER) (.*)$", line)
            if match:
                checks[match.group(1)] = match.group(2).strip()
        self.assertEqual(checks.get("HOST_GOOD"), "true", output[-2000:])
        self.assertEqual(checks.get("HOST_PORT"), "false", output[-2000:])
        self.assertEqual(checks.get("HOST_USER"), "false", output[-2000:])
        self.assertEqual(checks.get("HOST_SUFFIX"), "false", output[-2000:])
        self.assertEqual(checks.get("CLOSED_PANEL"), "false", output[-2000:])
        self.assertEqual(checks.get("CLOSED_BAR"), "true", output[-2000:])
        self.assertEqual(checks.get("OPEN_PANEL"), "true", output[-2000:])
        self.assertEqual(checks.get("BUSY_BEFORE"), "true 0", output[-2000:])
        self.assertEqual(checks.get("ACTIVE_CLEARED"), "true", output[-2000:])
        self.assertEqual(checks.get("BUSY_AFTER"), "false 0", output[-2000:])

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
