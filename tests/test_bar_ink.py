"""The bar slot's marks: derived against the surface they are drawn on.

This is a behaviour test, not a source pin: the real ActiveMark.js runs under a
headless Quickshell on the colours that failed on Alberto's bar (a #8a9bab
surface with frost's #869aac urgent at 1.02:1) and on a dark bar where the same
theme colour is fine. The colours the module picks are then scored against the
surface by this file's own WCAG implementation, so the module is judged by the
numbers and not by its own opinion of them.

ActiveMark.js is a byte-identical copy of ente-auth 062144b (checked below by
md5), and the surface rule it is fed is copied from that reference's
BarWidget.qml:37-38. The finished-state walk (dimMark) lives in this plugin's
own MarkStates.js and reuses the reference's helpers.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
QUICKSHELL = shutil.which("quickshell")

# The colours the defect was measured on, and dark bars for the control.
URGENT = "#869aac"
INK = "#0a0f1c"
LIGHT_SURFACE = "#8a9bab"
FROST_BAR = "#0a0f1c"
FROST_INK = "#d4d5d9"
NEAR_FLOOR = "#2a2f35"
# evergarden's ink on its own bar: 1.5x darker drops it to 3.77:1.
EVERGARDEN_INK = "#adc9bc"
EVERGARDEN_SURFACE = "#232a2e"


def _luminance(hex_colour):
    """WCAG relative luminance, written out here on purpose: an independent
    implementation of the formula the QML module uses."""
    raw = hex_colour.lstrip("#")
    channels = [int(raw[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]

    def linear(value):
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(value) for value in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = _luminance(a) + 0.05, _luminance(b) + 0.05
    return max(la, lb) / min(la, lb)


@unittest.skipUnless(QUICKSHELL, "quickshell is not installed")
class TestActiveMark(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness_source = r'''
import QtQuick
import Quickshell
import "ActiveMark.js" as ActiveMark
import "MarkStates.js" as MarkStates
Scope {
  id: root
  property color urgent: "%s"
  property color ink: "%s"
  property color lightSurface: "%s"
  property color frostBar: "%s"
  property color frostInk: "%s"
  property color nearFloor: "%s"
  property color evergardenInk: "%s"
  property color evergardenSurface: "%s"
  property color translucent: Qt.rgba(0.541, 0.608, 0.671, 0.35)
  property color noSurface: "transparent"
  Timer { interval: 500; running: true; repeat: false; onTriggered: Qt.quit() }
  Component.onCompleted: {
    function say(tag, value) { console.log("ACTIVEMARK " + tag + " " + value) }
    function live(tag, surface) {
      say(tag, ActiveMark.derive(root.urgent, root.ink, surface).toString())
    }
    live("LIGHT", root.lightSurface)
    live("FROST_BAR", root.frostBar)
    live("NEAR_FLOOR", root.nearFloor)
    live("TRANSPARENT", root.noSurface)
    live("TRANSLUCENT", root.translucent)
    say("DIM_DEEP", MarkStates.dimMark(root.frostInk, root.frostBar).toString())
    say("DIM_SHALLOW", MarkStates.dimMark(root.evergardenInk, root.evergardenSurface).toString())
    say("DIM_TRANSPARENT", MarkStates.dimMark(root.frostInk, root.noSurface).toString())
    say("PLAIN_DIM", Qt.darker(root.frostInk, 1.5).toString())
    say("URGENT_ON_LIGHT", ActiveMark.contrastRatio(root.urgent, root.lightSurface).toFixed(2))
    say("URGENT_ON_FROST_BAR", ActiveMark.contrastRatio(root.urgent, root.frostBar).toFixed(2))
  }
}
''' % (URGENT, INK, LIGHT_SURFACE, FROST_BAR, FROST_INK, NEAR_FLOOR,
       EVERGARDEN_INK, EVERGARDEN_SURFACE)
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("ActiveMark.js", "MarkStates.js"):
                shutil.copy2(os.path.join(ROOT, name), os.path.join(tmp, name))
            with open(os.path.join(tmp, "harness.qml"), "w", encoding="utf-8") as fh:
                fh.write(harness_source)
            env = dict(os.environ)
            env["QT_QPA_PLATFORM"] = "offscreen"
            env.pop("WAYLAND_DISPLAY", None)
            proc = subprocess.Popen(
                [QUICKSHELL, "-p", "harness.qml"], cwd=tmp, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                output, _ = proc.communicate(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                output, _ = proc.communicate()
        cls.output = output
        cls.checks = {}
        for line in output.splitlines():
            match = re.search(r"ACTIVEMARK ([A-Z_]+) (\S+)$", line)
            if match:
                cls.checks[match.group(1)] = match.group(2)

    def colour(self, tag):
        self.assertIn(tag, self.checks, self.output[-3000:])
        value = self.checks[tag]
        # QML prints "#aarrggbb" when alpha is under 1, "#rrggbb" otherwise.
        return value if len(value) == 7 else "#" + value[-6:]

    def test_a_light_bar_no_longer_takes_the_theme_urgent(self):
        # Frost: the theme urgent is 1.02:1 on this surface, i.e. invisible.
        self.assertAlmostEqual(float(self.checks["URGENT_ON_LIGHT"]), 1.02,
                               places=2, msg=self.output[-3000:])
        mark = self.colour("LIGHT")
        self.assertNotEqual(mark.lower(), URGENT,
                            "the theme urgent was kept on a surface it vanishes on")
        self.assertGreaterEqual(contrast(mark, LIGHT_SURFACE), 4.5,
                                "the mark still does not clear the floor: %s" % mark)

    def test_a_dark_bar_keeps_the_theme_urgent(self):
        # Frost's own bar: the same urgent that vanishes on a light bar is
        # 6.59:1 there, so it stays exactly as it is.
        self.assertGreater(float(self.checks["URGENT_ON_FROST_BAR"]), 4.5,
                           self.output[-3000:])
        self.assertEqual(self.colour("FROST_BAR").lower(), URGENT,
                         "the theme urgent reads on this surface and was replaced")
        # A surface the theme urgent only just clears keeps it too: the rule is
        # the floor, not a preference for the ink.
        self.assertEqual(self.colour("NEAR_FLOOR").lower(), URGENT,
                         self.output[-3000:])

    def test_a_transparent_bar_falls_back_to_the_bar_ink(self):
        # The surface is alpha 0 there (the caller's rule), so nothing can be
        # measured: the ink is the colour the bar adapted to the wallpaper.
        self.assertEqual(self.colour("TRANSPARENT").lower(), INK,
                         self.output[-3000:])

    def test_a_translucent_surface_is_not_what_is_on_screen(self):
        self.assertEqual(self.colour("TRANSLUCENT").lower(), INK,
                         self.output[-3000:])

    def test_the_finished_end_of_the_change_clears_the_floor_too(self):
        # evergarden: the theme ink is 8.22:1 on its own bar, so a finished
        # mark can be quieter than it and still read. It must be quieter (that
        # is what finished looks like) and never under the floor.
        shallow = self.colour("DIM_SHALLOW")
        self.assertGreaterEqual(contrast(shallow, EVERGARDEN_SURFACE), 4.5,
                                "the finished mark is unreadable: %s" % shallow)
        self.assertLessEqual(contrast(shallow, EVERGARDEN_SURFACE),
                             contrast(EVERGARDEN_INK, EVERGARDEN_SURFACE),
                             "the finished mark is louder than the ink: %s" % shallow)
        self.assertNotEqual(shallow.lower(), EVERGARDEN_INK.lower())
        # The same on a dark bar, from the other side of the scale.
        deep = self.colour("DIM_DEEP")
        self.assertGreaterEqual(contrast(deep, FROST_BAR), 4.5, self.output[-3000:])
        self.assertLess(contrast(deep, FROST_BAR), contrast(FROST_INK, FROST_BAR),
                        self.output[-3000:])
        # A surface that cannot be sampled keeps the darkening it always had.
        self.assertEqual(self.colour("DIM_TRANSPARENT").lower(),
                         self.colour("PLAIN_DIM").lower(), self.output[-3000:])

    def test_the_reference_copy_is_byte_identical(self):
        # The point of copying ActiveMark.js rather than writing it is that a
        # reviewer can check it with one command. Any local addition belongs in
        # MarkStates.js, not in here.
        import hashlib
        with open(os.path.join(ROOT, "ActiveMark.js"), "rb") as fh:
            digest = hashlib.md5(fh.read()).hexdigest()
        self.assertEqual(digest, "c4c6d559d66530b883e433e0fd40d825",
                         "ActiveMark.js drifted from ente-auth 062144b; local "
                         "maths belongs in MarkStates.js")

    def test_the_live_and_finished_marks_are_not_the_same_colour(self):
        # Both ends are measured above; this pins that the two states do not
        # collapse into one mark. The glyph (a dot while live, a check when
        # finished) and the label (a clock against "FT") carry the state; the
        # colour only has to stay different.
        self.assertNotEqual(self.colour("LIGHT").lower(),
                            self.colour("DIM_SHALLOW").lower(), self.output[-3000:])


if __name__ == "__main__":
    unittest.main()
