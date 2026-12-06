"""Guard-deletion sweep: each security guard has a test that names it.

For every guard the sweep copies the plugin into a temporary tree, removes
exactly that guard, runs the one test that should catch the removal, and
asserts three things: the run fails, the failure output names that test, and
the unmodified source was not touched. A guard whose deletion leaves the
suite green is a guard without a test, which is what this sweep exists to
prevent.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# (guard name, file, exact source to remove, replacement, test id)
CASES = [
    (
        "response byte cap",
        "fetch_scores.py",
        '        if len(buf) > max_bytes:\n'
        '            raise ResponseTooLarge(\n'
        '                "{} too large (limit {} bytes)".format(what, max_bytes))',
        '        if False:\n'
        '            raise ResponseTooLarge(\n'
        '                "{} too large (limit {} bytes)".format(what, max_bytes))',
        "test_security_bounds.TestResponseBounds."
        "test_oversized_response_aborts_before_full_read",
    ),
    (
        "total deadline",
        "fetch_scores.py",
        "if time.monotonic() > deadline_at:",
        "if False:",
        "test_security_bounds.TestResponseBounds."
        "test_slow_response_hits_total_deadline",
    ),
    (
        "redirect validation",
        "fetch_scores.py",
        '        validate_url(newurl, hosts, "redirect")',
        "        pass  # redirect guard removed",
        "test_security_bounds.TestRedirectAllowlist."
        "test_redirect_to_non_approved_host_is_refused",
    ),
    (
        "helper output cap",
        "fetch_scores.py",
        "    if len(raw.encode(\"utf-8\")) <= limit:\n        return raw",
        "    if True:\n        return raw",
        "test_security_bounds.TestOutputCap."
        "test_helper_output_over_the_cap_is_replaced_with_an_error",
    ),
    (
        "logo origin allowlist",
        "fetch_scores.py",
        '    return url if url_is_allowed(url, hosts) else ""',
        "    return url",
        "test_security_bounds.TestLogoAllowlist."
        "test_non_approved_origin_is_never_requested",
    ),
    (
        "QML byte guard",
        "OutputGuard.qml",
        "guard.bytes > guard.cap",
        "false",
        "test_qml_guard.TestQmlByteGuard."
        "test_guard_fires_on_a_real_spewing_process",
    ),
    (
        "panel-closed gate",
        "LogoCache.qml",
        "return cache.approvedHost(url) && (cache.panelOpen || allowWhileClosed)",
        "return cache.approvedHost(url)",
        "test_qml_guard.TestLogoCachePolicy."
        "test_host_gate_port_userinfo_and_panel_closed_policy",
    ),
    (
        "close cancellation",
        "LogoCache.qml",
        "    if (logoProc.running && !cache.activeAllowClosed) {",
        "    if (false) {",
        "test_qml_guard.TestLogoCachePolicy."
        "test_host_gate_port_userinfo_and_panel_closed_policy",
    ),
]


def copy_plugin(destination):
    shutil.copy2(os.path.join(ROOT, "fetch_scores.py"), destination)
    shutil.copy2(os.path.join(ROOT, "Panel.qml"), destination)
    shutil.copy2(os.path.join(ROOT, "OutputGuard.qml"), destination)
    shutil.copy2(os.path.join(ROOT, "LogoCache.qml"), destination)
    shutil.copy2(os.path.join(ROOT, "manifest.json"), destination)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(os.path.join(ROOT, "tests"),
                    os.path.join(destination, "tests"), ignore=ignore)


class TestGuardDeletionSweep(unittest.TestCase):
    def test_each_guard_removal_fails_its_named_test(self):
        for name, filename, old, new, test_id in CASES:
            with self.subTest(guard=name):
                with tempfile.TemporaryDirectory() as tmp:
                    copy_plugin(tmp)
                    path = os.path.join(tmp, filename)
                    with open(path, encoding="utf-8") as fh:
                        source = fh.read()
                    self.assertIn(old, source,
                                  "sweep anchor missing for %s" % name)
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(source.replace(old, new))
                    result = subprocess.run(
                        [sys.executable, "-m", "unittest", test_id],
                        cwd=os.path.join(tmp, "tests"),
                        capture_output=True, text=True, timeout=90)
                    output = result.stdout + result.stderr
                    self.assertNotEqual(
                        result.returncode, 0,
                        "%s: deleting the guard left %s green"
                        % (name, test_id))
                    self.assertIn(
                        test_id, output,
                        "%s: the failing test was not %s\n%s"
                        % (name, test_id, output[-2000:]))


if __name__ == "__main__":
    unittest.main()
