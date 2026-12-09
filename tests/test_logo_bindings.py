"""A `visible:`/`source:` binding must never fetch a logo.

LogoCache.source() is not a query: it enqueues into `cache.queue`, and pump()
drains that queue. A binding that read the queue while enqueue wrote it
therefore re-entered itself on every drain. That is the loop the shell logged
as "Binding loop detected for property visible" (28 lines in ten minutes from
the bar logo). The rule these tests pin: bindings read `cachedLogoSource()`,
which only looks at `cache.sources`, and fetches start from event handlers
through `requestLogo()`/`requestLogos()`.

Panel.qml cannot be instantiated outside the Omarchy shell, so the binding
shape is checked from the source; the cache lookup is also exercised as
behaviour against the real LogoCache in tests/test_qml_guard.py.
"""
import os
import re
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PANEL = os.path.join(ROOT, "Panel.qml")
CACHE = os.path.join(ROOT, "LogoCache.qml")

# Anything on this list either enqueues or calls the function that does.
FETCHING_CALLS = (
    "approvedLogoSource",   # the pre-fix name: it called logoCache.source()
    "logoCache.source(",    # enqueues into cache.queue
    ".enqueue(",            # the write that closes the loop
    "requestLogo(",         # the fetch entry point, for events only
    "requestLogos(",
)


class PanelBindingShape(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(PANEL, encoding="utf-8") as fh:
            cls.lines = fh.read().splitlines()

    def bindings(self):
        """(line number, stripped line) for every `visible:`/`source:` binding."""
        for number, line in enumerate(self.lines, 1):
            if re.match(r"^\s*(visible|source)\s*:", line):
                yield number, line.strip()

    def test_no_visible_or_source_binding_fetches_a_logo(self):
        offenders = ["%d: %s" % (number, line)
                     for number, line in self.bindings()
                     if any(call in line for call in FETCHING_CALLS)]
        self.assertEqual([], offenders,
                         "a logo binding must not fetch: it writes cache.queue "
                         "while reading it, which is the visible-property "
                         "binding loop")

    def test_every_logo_binding_reads_the_cache(self):
        # Seven Image elements: two in the bar, two per live row, two per
        # result row, one per team-search row. visible + source each.
        reads = [number for number, line in self.bindings()
                 if "cachedLogoSource(" in line]
        self.assertEqual(14, len(reads), reads)

    def test_the_visibility_predicate_is_a_comparison_not_a_side_effect(self):
        for number, line in self.bindings():
            if not line.startswith("visible:") or "Logo" not in line:
                continue
            self.assertIn('!== ""', line, "%d: %s" % (number, line))

    def test_cached_logo_source_never_fetches(self):
        # The binding-side helper is the second half of the guard: renaming the
        # fetch out of the bindings is not enough if this function starts
        # enqueuing again.
        text = "\n".join(self.lines)
        start = text.index("function cachedLogoSource(")
        body = text[start:text.index("\n  }", start)]
        self.assertNotIn("logoCache.source(", body)
        self.assertIn("logoCache.cached(", body)

    def test_the_fetch_is_started_from_events(self):
        text = "\n".join(self.lines)
        for handler in ("onBarMatchChanged: root.requestLogos()",
                        "onLiveMatchesChanged: root.requestLogos()",
                        "onVisibleResultsChanged: root.requestLogos()",
                        "onSearchHitsChanged: root.requestLogos()"):
            self.assertIn(handler, text, handler)
        # Opening the panel fetches what the already-loaded lists draw.
        opened = text[text.index("onOpenedChanged: {"):]
        self.assertIn("root.requestLogos()", opened[:600])


class CacheLookupIsPure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(CACHE, encoding="utf-8") as fh:
            cls.qml = fh.read()

    def function_body(self, name):
        start = self.qml.index("function %s(" % name)
        end = self.qml.index("\n  }", start)
        return self.qml[start:end]

    def test_cached_reads_and_never_enqueues(self):
        body = self.function_body("cached")
        for banned in ("enqueue", "pump", "queue", "activeUrl", "source("):
            self.assertNotIn(banned, body, banned)
        self.assertIn("cache.sources[text]", body)
        self.assertIn("cache.wouldRequest(", body)

    def test_source_still_enqueues_and_says_it_is_not_a_query(self):
        # The fetching call keeps its behaviour; its doc comment is the
        # contract that keeps it out of bindings.
        body = self.function_body("source")
        self.assertIn("cache.enqueue(text, allowWhileClosed)", body)


if __name__ == "__main__":
    unittest.main()
