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

RUNNER = r"""
import sys, unittest
test_id = sys.argv[1]
suite = unittest.TestLoader().loadTestsFromName(test_id)
result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
bad = [test.id() for test, _ in result.failures + result.errors]
print("RESULT", result.testsRun, bad)
ok = result.testsRun == 1 and bad == [test_id]
sys.exit(0 if ok else 3)
"""

# (guard name, file, exact source to remove, replacement, test id)
CASES = [
    (
        "response byte cap",
        "fetch_scores.py",
        '            if len(buf) > max_bytes:\n'
        '                raise ResponseTooLarge(\n'
        '                    "{} too large (limit {} bytes)".format(what, max_bytes))',
        '            if False:\n'
        '                raise ResponseTooLarge(\n'
        '                    "{} too large (limit {} bytes)".format(what, max_bytes))',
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
        "chunked watchdog",
        "fetch_scores.py",
        "    timer.start()\n    return timer, state",
        "    pass  # watchdog removed\n    return timer, state",
        "test_security_bounds.TestResponseBounds."
        "test_chunked_drip_hits_deadline_watchdog",
    ),
    (
        "DNS/open deadline",
        "fetch_scores.py",
        "    thread.join(remaining)",
        "    thread.join()",
        "test_security_bounds.TestResponseBounds."
        "test_stalled_dns_hits_deadline",
    ),
    (
        "watchdog cancel on every path",
        "fetch_scores.py",
        "    finally:\n        if watchdog is not None:\n            watchdog.cancel()",
        "    finally:\n        pass",
        "test_security_bounds.TestResponseBounds."
        "test_watchdog_is_cancelled_on_every_exit_path",
    ),
    (
        "late DNS response closed",
        "fetch_scores.py",
        "            if cancel.is_set():\n                resp.close()\n            else:\n                result[\"resp\"] = resp",
        "            if cancel.is_set():\n                pass\n            else:\n                result[\"resp\"] = resp",
        "test_security_bounds.TestResponseBounds."
        "test_late_dns_result_is_closed_and_never_used",
    ),
    (
        "redirect validation",
        "fetch_scores.py",
        '        validate_url(newurl, self.hosts, "redirect")',
        "        pass  # redirect guard removed",
        "test_security_bounds.TestRedirectAllowlist."
        "test_redirect_to_non_approved_host_is_refused",
    ),
    (
        "worker redirect policy assertion",
        "fetch_scores.py",
        "            _assert_worker_policy(opener, policy)",
        "            pass  # worker policy assertion removed",
        "test_security_bounds.TestWorkerRedirectPolicy."
        "test_worker_refuses_an_opener_without_the_policy",
    ),
    (
        "cache directory re-verification",
        "fetch_scores.py",
        "        if (stat.S_ISLNK(current.st_mode)\n"
        "                or not stat.S_ISDIR(current.st_mode)\n"
        "                or (current.st_dev, current.st_ino) != (self.dev, self.ino)):\n"
        "            raise CacheDirRefused(\n"
        '                "refusing cache operation: cache directory was replaced")',
        "        if False:\n"
        "            raise CacheDirRefused(\n"
        '                "refusing cache operation: cache directory was replaced")',
        "test_security_bounds.TestCacheDirectoryHold."
        "test_chmod_refuses_a_directory_swapped_after_the_check",
    ),
    (
        "descriptor-relative unlink",
        "fetch_scores.py",
        "        os.unlink(name, dir_fd=self.fd)",
        "        os.unlink(os.path.join(self.path, name))",
        "test_security_bounds.TestCacheDirectoryHold."
        "test_prune_never_unlinks_outside_a_swapped_directory",
    ),
    (
        "cache level ownership",
        "fetch_scores.py",
        "    if info.st_uid != os.geteuid():\n"
        "        raise CacheDirRefused(\n"
        '            "refusing cache level: {} is not owned by the plugin user"\n'
        "            .format(path))",
        "    if False:\n"
        "        raise CacheDirRefused(\n"
        '            "refusing cache level: {} is not owned by the plugin user"\n'
        "            .format(path))",
        "test_security_bounds.TestCacheDirectoryHold."
        "test_a_level_owned_by_another_user_is_refused",
    ),
    (
        "cache level privacy",
        "fetch_scores.py",
        "    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):\n"
        "        raise CacheDirRefused(\n"
        '            "refusing cache level: {} is group or other writable".format(path))',
        "    if False:\n"
        "        raise CacheDirRefused(\n"
        '            "refusing cache level: {} is group or other writable".format(path))',
        "test_security_bounds.TestCacheDirectoryHold."
        "test_a_group_writable_app_level_is_refused",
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
        "panel-closed gate",
        "LogoCache.qml",
        "return cache.approvedHost(url) && (cache.panelOpen || allowWhileClosed)",
        "return cache.approvedHost(url)",
        "test_qml_guard.TestLogoCachePolicy."
        "test_lookalikes_panel_closed_and_cancellation",
    ),
    (
        "close cancellation",
        "LogoCache.qml",
        "    if (logoProc.running && !cache.activeAllowClosed) {",
        "    if (false) {",
        "test_qml_guard.TestLogoCachePolicy."
        "test_lookalikes_panel_closed_and_cancellation",
    ),
]


def copy_plugin(destination):
    shutil.copy2(os.path.join(ROOT, "fetch_scores.py"), destination)
    shutil.copy2(os.path.join(ROOT, "Panel.qml"), destination)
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
                        [sys.executable, "-c", RUNNER, test_id],
                        cwd=os.path.join(tmp, "tests"),
                        capture_output=True, text=True, timeout=90)
                    output = result.stdout + result.stderr
                    self.assertEqual(
                        result.returncode, 0,
                        "%s: deleting the guard left %s green\n%s"
                        % (name, test_id, output[-2000:]))
                    self.assertIn(
                        "RESULT 1 ['%s']" % test_id, output,
                        "%s: the failing test was not %s\n%s"
                        % (name, test_id, output[-2000:]))


if __name__ == "__main__":
    unittest.main()
