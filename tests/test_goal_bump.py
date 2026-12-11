"""The goal bump: event-driven, one timeline, derived accent.

Panel.qml cannot be instantiated outside the Omarchy shell, so the wiring is
pinned from the source, the way the rest of this suite pins Panel.qml policy.

What is pinned here is the shape that makes the bump safe and honest:

* one starting point -- startGoalBump() -- called from the payload handler and
  nowhere else, so a refresh that did not change a score cannot start it;
* no property-change handler that starts it, which is the binding-loop shape
  this plugin already fixed once (a handler that writes the state it reads);
* the shared timeline the bar number and the panel row both read. The panel
  rows are Repeater delegates over a fresh array: every payload rebuilds them
  (the same reason the logo fetches had to leave the bindings), so a row that
  owned its animation would fire on every refresh or lose the one it had;
* the accent derived with ActiveMark.derive() against the surface the number is
  drawn on -- the bar surface for the bar, the row's own backdrop (card plus
  selection tint) for the panel row -- never a literal colour;
* the reduced-motion path: the manifest switch and the shell's own animations
  switch both remove the movement and keep the accent.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
QUICKSHELL = shutil.which("quickshell")


def contrast_on_screen(colour, surface):
    """WCAG contrast, written here so the module is not judged by itself."""
    def luminance(rgb):
        values = []
        for value in rgb:
            channel = value / 255.0
            values.append(channel / 12.92 if channel <= 0.03928
                          else ((channel + 0.055) / 1.055) ** 2.4)
        return 0.2126 * values[0] + 0.7152 * values[1] + 0.0722 * values[2]
    la, lb = luminance(colour), luminance(surface)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
        return fh.read()


class TestManifest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(read("manifest.json"))
        cls.widget = cls.manifest["barWidget"]
        cls.schema = {entry["key"]: entry for entry in cls.widget["schema"]}

    def test_version_is_bumped_for_the_goal_bump(self):
        self.assertEqual(self.manifest["version"], "1.6.7")

    def test_goal_bump_is_a_boolean_schema_field_on_by_default(self):
        # The shell's schema accepts boolean (first-party bar widgets use it),
        # so no integer stand-in is needed.
        entry = self.schema["goalBumpEnabled"]
        self.assertEqual(entry["type"], "boolean")
        self.assertIs(entry["defaultValue"], True)
        self.assertIs(self.widget["defaults"]["goalBumpEnabled"], True)
        # Plain language, and long enough to say what happens with it off.
        self.assertTrue(entry["label"].strip())
        self.assertGreater(len(entry["description"]), 60)
        self.assertIn("accent", entry["description"])


class TestGoalBumpWiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qml = read("Panel.qml")

    def board_data(self):
        start = self.qml.index("  function onBoardData(data, panelEpoch) {")
        return self.qml[start:self.qml.index("\n  }\n", start)]

    def test_the_bump_starts_from_the_payload_handler_only(self):
        self.assertEqual(self.qml.count("root.startGoalBump("), 1)
        self.assertIn("root.startGoalBump(", self.board_data())
        # Never a property-change handler: that is how a pulse re-triggers
        # itself, and onScoreKeyChanged was exactly that shape.
        for handler in ("onScoreKeyChanged", "onGoalScaleChanged",
                        "onGoalLitChanged", "onGoalIdsChanged",
                        "onBarGoalLitChanged", "onScoreArmedChanged"):
            self.assertNotIn(handler, self.qml)

    def test_the_bump_starts_after_the_new_scores_land(self):
        board = self.board_data()
        # The change is read against the previous payload BEFORE the new list
        # lands, and the bump starts AFTER it, so the number on screen is the
        # new one when it moves.
        self.assertLess(board.index("root.noteGoalChange(live)"),
                        board.index("root.liveMatches = live"))
        self.assertLess(board.index("root.liveMatches = live"),
                        board.index("root.startGoalBump("))
        # And before the panel-open gate, so a closed panel still bumps the bar.
        self.assertLess(board.index("root.startGoalBump("),
                        board.index("if (!root.opened || panelEpoch !== root.panelEpoch)"))

    def test_an_unchanged_score_reports_no_change(self):
        note = self.qml[self.qml.index("  function noteGoalChange(live) {"):]
        note = note[:note.index("\n  }\n")]
        # A previous line must exist and differ; a match that starts is not a
        # goal, and an unchanged payload returns empty ids.
        self.assertIn("seen[id] !== undefined && seen[id] !== pair", note)
        self.assertIn("root.seenBarKey !== \"\" && key !== \"\" && key !== root.seenBarKey", note)
        self.assertIn("var ids = []", note)

    def test_the_old_pulse_is_gone_and_nothing_else_drives_scale(self):
        self.assertNotIn("goalPulse", self.qml)
        # Scale is read from the shared timeline by the two surfaces and written
        # by the three animators only.
        self.assertEqual(self.qml.count("scale: root.goalScale"), 0)
        writers = [line.strip() for line in self.qml.splitlines()
                   if "goalScale =" in line]
        self.assertEqual(writers, ["else root.goalScale = 1"])
        self.assertEqual(self.qml.count("NumberAnimation { target: root; "
                                        "property: \"goalScale\""), 3)
        # ScaleAnimator takes no property name (it animates target.scale) and
        # writes on the render thread, where a binding never sees it: the shared
        # timeline must be a plain property animation.
        self.assertNotIn("ScaleAnimator {", self.qml)

    def test_no_binding_writes_the_goal_state_it_reads(self):
        """Every write to the bump's state sits in a handler the bump owns.

        A binding that assigns the property it also reads is the loop the shell
        reports as "Binding loop detected". The bump's state is written in three
        places -- noteGoalChange() (the payload memory), startGoalBump(), and the
        timer that closes the accent window -- plus the three animators that own
        goalScale. Nothing else may write it.
        """

        def span(marker):
            start = self.qml.index(marker)
            end = self.qml.index("\n  }\n", start)
            return start, end

        owned = [span("  function noteGoalChange(live) {"),
                 span("  function startGoalBump(ids, barChanged) {"),
                 span("    id: goalBumpTimer")]
        for name in ("noteGoalChange", "startGoalBump"):
            marker = "  function %s(" % name
            start = self.qml.index(marker)
            owned.append((start, self.qml.index("\n  }\n", start)))

        state = ("goalScale", "goalLit", "barGoalLit", "goalIds",
                 "seenScores", "seenBarKey")
        offenders = []
        offset = 0
        for line in self.qml.splitlines(keepends=True):
            assigned = any("root.%s =" % name in line for name in state)
            if assigned:
                inside = any(lo <= offset < hi for lo, hi in owned)
                if not inside:
                    offenders.append(line.strip())
            offset += len(line)
        self.assertEqual([], offenders,
                         "goal state written outside the bump's own handlers: "
                         "a binding that writes what it reads is the loop shape")

    def test_one_timeline_both_surfaces_read(self):
        self.assertIn("property real goalScale: 1", self.qml)
        self.assertIn("property bool goalLit: false", self.qml)
        # Bar number: accent while lit, scale from the shared timeline, gated on
        # the reduced-motion flag.
        # one colour property per surface, read by all three pieces
        self.assertIn("readonly property color scoreColour: root.barGoalLit "
                      "? root.barGoalAccent", self.qml)
        self.assertEqual(self.qml.count("color: barScore.scoreColour"), 3)
        self.assertIn("scale: root.goalMotion && root.barGoalLit ? root.goalScale : 1",
                      self.qml)
        # Panel row: same two reads, for the ids whose score changed.
        self.assertIn("readonly property bool goalRow: root.goalLit", self.qml)
        self.assertIn("root.goalIds.indexOf(String(matchBlock.modelData.id)) !== -1",
                      self.qml)
        self.assertIn("scale: root.goalMotion && root.barGoalLit ? root.goalScale : 1",
                      self.qml)
        self.assertIn("scale: root.goalMotion && rowScore.goalRow ? root.goalScale : 1",
                      self.qml)

    def test_the_row_is_not_triggered_by_its_own_delegate(self):
        # Every payload rebuilds the delegates, so a per-row change handler or a
        # Component.onCompleted would fire the bump on a plain refresh.
        row = self.qml[self.qml.index("        id: rowScore"):]
        row = row[:row.index("MouseArea")]
        self.assertNotIn("restart()", row)
        self.assertNotIn("Component.onCompleted", row)
        self.assertNotIn("root.goalIds =", row)
        self.assertNotIn("root.goalLit =", row)

    def block(self, marker):
        """The object that contains `marker`, from its declaration line to its brace."""
        start = self.qml.index(marker)
        brace = self.qml.rindex("{", 0, start)
        line_start = self.qml.rindex("\n", 0, brace) + 1
        depth = 0
        for index in range(brace, len(self.qml)):
            char = self.qml[index]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return self.qml[line_start:index + 1]
        raise AssertionError("unbalanced block for %r" % marker)

    def test_the_score_is_three_pieces_and_only_the_digits_scale(self):
        """The split exists so the bump can grow the digits and nothing else.

        Three pieces per surface, in the order home abbreviation, score line,
        away abbreviation. The scale and its centre origin live on the digits;
        the abbreviations carry no scale at all; and the rows have no spacing of
        their own because the single spaces live inside the outer pieces, which
        is what keeps the resting layout the old single Text's.
        """
        for surface, prefix in (("bar", "barScore"), ("panel", "rowScore")):
            row = self.block("id: %s\n" % prefix)
            self.assertIn("Row {", row, surface)
            self.assertIn("spacing: 0", row, surface)
            home = self.block("id: %sHome" % prefix)
            digits = self.block("id: %sDigits" % prefix)
            away = self.block("id: %sAway" % prefix)
            # order on screen is the order in the file, which is the order the Row
            # lays them out
            self.assertLess(row.index(prefix + "Home"),
                            row.index(prefix + "Digits"), surface)
            self.assertLess(row.index(prefix + "Digits"),
                            row.index(prefix + "Away"), surface)
            self.assertIn("scale:", digits, surface)
            self.assertIn("root.goalScale", digits, surface)
            self.assertIn("transformOrigin: Item.Center", digits, surface)
            self.assertNotIn("scale:", home, surface)
            self.assertNotIn("scale:", away, surface)
            # each piece renders one of the three strings, in the split
            self.assertIn("root.scoreHome(", home, surface)
            self.assertIn("root.scoreDigits(", digits, surface)
            self.assertIn("root.scoreAway(", away, surface)

    def test_the_three_pieces_are_the_old_string_split_around_its_spaces(self):
        # Same fields, same concatenation, same side of the digits for the
        # spaces: a change here changes what the number looks like at rest.
        home = self.qml[self.qml.index("  function scoreHome(m) {"):]
        home = home[:home.index("\n  }\n")]
        self.assertIn('return m.home.abbr + " "', home)
        digits = self.qml[self.qml.index("  function scoreDigits(m) {"):]
        digits = digits[:digits.index("\n  }\n")]
        self.assertIn('return m.home.score + "–" + m.away.score', digits)
        away = self.qml[self.qml.index("  function scoreAway(m) {"):]
        away = away[:away.index("\n  }\n")]
        self.assertIn('return " " + m.away.abbr', away)
        # and the old single-string helper is gone, so nothing can quietly go
        # back to one Text
        self.assertNotIn("function scoreText(", self.qml)

    def test_the_accent_is_derived_on_the_surface_the_number_sits_on(self):
        self.assertIn("readonly property color barGoalAccent: "
                      "ActiveMark.derive(Commons.Color.accent, barForeground, barSurface)",
                      self.qml)
        self.assertIn("readonly property color panelCard: Commons.Color.popups.background",
                      self.qml)
        # the rounded-down blend lives in MarkStates.rowSurface(), so the colour
        # is derived against the surface the compositor paints, not the ideal mix
        self.assertIn("return selected\n"
                      "      ? MarkStates.rowSurface(root.panelCard, root.accent, 0.14)",
                      self.qml)
        self.assertIn("readonly property color scoreColour: goalRow", self.qml)
        self.assertIn("? ActiveMark.derive(root.accent, root.foreground,", self.qml)
        self.assertIn("root.rowSurface(selectedRow))", self.qml)
        self.assertIn("color: rowScore.scoreColour", self.qml)
        self.assertEqual(self.qml.count("color: rowScore.scoreColour"), 3)
        # the derivation happens once per surface, not once per Text
        self.assertEqual(self.qml.count("ActiveMark.derive(root.accent, "
                                        "root.foreground,"), 1)
        # No literal colour anywhere in the goal-bump block.
        start = self.qml.index("  // -------------------------------------------------------------- goal bump")
        block = self.qml[start:self.qml.index("  // Team selection", start)]
        self.assertNotIn("#", block)

    def test_motion_is_about_twice_the_old_bump_and_settles_through(self):
        # 180 + 280 ms was the old pulse; the new one sums to 900 ms and passes
        # below rest before it returns.
        self.assertIn("readonly property int goalBumpInMs: 220", self.qml)
        self.assertIn("readonly property int goalBumpSettleMs: 320", self.qml)
        self.assertIn("readonly property int goalBumpRestMs: 360", self.qml)
        self.assertIn("readonly property int goalBumpMs: root.goalBumpInMs + "
                      "root.goalBumpSettleMs + root.goalBumpRestMs", self.qml)
        self.assertIn("interval: root.goalBumpMs", self.qml)
        self.assertIn("from: 1; to: 1.45; duration: root.goalBumpInMs", self.qml)
        self.assertIn("from: 1.45; to: 0.97; duration: root.goalBumpSettleMs", self.qml)
        self.assertIn("from: 0.97; to: 1; duration: root.goalBumpRestMs", self.qml)

    def test_reduced_motion_keeps_the_accent_and_drops_the_movement(self):
        self.assertIn("var v = setting(\"goalBumpEnabled\", true)", self.qml)
        self.assertIn("return v === true || Number(v) === 1", self.qml)
        self.assertIn("readonly property bool goalMotion: root.goalBumpWanted && "
                      "!Style.reduceMotion", self.qml)
        # The scale only follows the animation when motion is allowed...
        self.assertIn("if (root.goalMotion) goalBump.restart()", self.qml)
        # ...and the accent window opens either way.
        start = self.qml[self.qml.index("  function startGoalBump(ids, barChanged) {"):]
        start = start[:start.index("\n  }\n")]
        self.assertLess(start.index("root.goalLit = true"),
                        start.index("if (root.goalMotion)"))
        self.assertIn("else root.goalScale = 1", start)
        # The window is cleared on both surfaces when it ends.
        timer = self.qml[self.qml.index("    id: goalBumpTimer"):]
        timer = timer[:timer.index("\n  }\n")]
        self.assertIn("root.goalLit = false", timer)
        self.assertIn("root.barGoalLit = false", timer)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(QUICKSHELL, "quickshell is not installed")
class TestRowSurfaceOnScreen(unittest.TestCase):
    """The row accent against the surface the compositor actually paints.

    The float mix of card and accent is #d2def5 on Catppuccin Latte, but the
    screen is 8-bit and the blend rounds down to #d1ddf4. Deriving against the
    ideal mix stopped one step early (#305dbd, 4.49:1) and shipped a colour
    under the floor for the whole accent window. This runs the real
    MarkStates.rowSurface() and ActiveMark.derive() and checks the colour they
    pick against the measured 8-bit surfaces, using an independent WCAG
    implementation here.
    """

    LATTE_CARD = (239, 241, 245)       # #eff1f5, popups.background
    LATTE_ACCENT = (30, 102, 245)      # #1e66f5
    LATTE_INK = (76, 79, 105)          # #4c4f69
    LATTE_ROW_ON_SCREEN = (209, 221, 244)   # #d1ddf4, measured on the panel
    TOKYO_CARD = (26, 27, 38)          # #1a1b26
    TOKYO_ACCENT = (122, 162, 247)     # #7aa2f7
    TOKYO_INK = (169, 177, 214)        # #a9b1d6
    TOKYO_ROW_ON_SCREEN = (39, 46, 68)      # #272e44, measured on the panel

    @classmethod
    def setUpClass(cls):
        harness_source = r'''
import QtQuick
import Quickshell
import "ActiveMark.js" as ActiveMark
import "MarkStates.js" as MarkStates
Scope {
  id: root
  property color latteCard: "#eff1f5"
  property color latteAccent: "#1e66f5"
  property color latteInk: "#4c4f69"
  property color tokyoCard: "#1a1b26"
  property color tokyoAccent: "#7aa2f7"
  property color tokyoInk: "#a9b1d6"
  property color translucentCard: Qt.rgba(0.937, 0.945, 0.961, 0.6)
  Timer { interval: 500; running: true; repeat: false; onTriggered: Qt.quit() }
  Component.onCompleted: {
    function say(tag, value) { console.log("ROW " + tag + " " + value) }
    var latte = MarkStates.rowSurface(root.latteCard, root.latteAccent, 0.14)
    var tokyo = MarkStates.rowSurface(root.tokyoCard, root.tokyoAccent, 0.14)
    say("LATTE_SURFACE", latte.toString())
    say("TOKYO_SURFACE", tokyo.toString())
    say("LATTE_COLOUR", ActiveMark.derive(root.latteAccent, root.latteInk, latte).toString())
    say("TOKYO_COLOUR", ActiveMark.derive(root.tokyoAccent, root.tokyoInk, tokyo).toString())
    say("LATTE_ON_SCREEN", ActiveMark.contrastRatio(
      ActiveMark.derive(root.latteAccent, root.latteInk, latte), "#d1ddf4").toFixed(4))
    say("TOKYO_ON_SCREEN", ActiveMark.contrastRatio(
      ActiveMark.derive(root.tokyoAccent, root.tokyoInk, tokyo), "#272e44").toFixed(4))
    say("LATTE_FLOAT_MIX", ActiveMark.mix(root.latteCard, root.latteAccent, 0.14).toString())
    say("TRANSLUCENT_SURFACE", MarkStates.rowSurface(root.translucentCard, root.latteAccent, 0.14).toString())
    say("TRANSLUCENT_COLOUR", ActiveMark.derive(root.latteAccent, root.latteInk,
      MarkStates.rowSurface(root.translucentCard, root.latteAccent, 0.14)).toString())
  }
}
'''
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
        cls.checks = {}
        for line in output.splitlines():
            match = re.search(r"ROW ([A-Z_]+) (\S+)$", line)
            if match:
                cls.checks[match.group(1)] = match.group(2)

    def rgb(self, tag):
        text = self.checks[tag].lstrip("#")
        return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))

    def test_the_surface_is_never_brighter_than_the_float_mix(self):
        # one 8-bit level down on every channel: at most the mix, and on Latte
        # at or below the surface the screen really shows
        latte = self.rgb("LATTE_SURFACE")
        mixed = self.rgb("LATTE_FLOAT_MIX")
        for got, want in zip(latte, mixed):
            self.assertLessEqual(got, want)
        for got, want in zip(latte, self.LATTE_ROW_ON_SCREEN):
            self.assertLessEqual(got, want)

    def test_the_latte_row_accent_clears_the_floor_on_the_real_surface(self):
        colour = self.rgb("LATTE_COLOUR")
        real = self.LATTE_ROW_ON_SCREEN
        self.assertEqual(colour, (51, 92, 182),
                         "Latte owes the row #335cb6, the step above #305dbd")
        self.assertGreaterEqual(contrast_on_screen(colour, real), 4.5,
                                "row accent must clear 4.5:1 on the composited row")

    def test_the_tokyo_row_accent_still_clears_the_floor(self):
        for got, want in zip(self.rgb("TOKYO_SURFACE"), self.TOKYO_ROW_ON_SCREEN):
            self.assertLessEqual(got, want)
        self.assertEqual(self.rgb("TOKYO_COLOUR"), self.TOKYO_ACCENT)
        self.assertGreaterEqual(contrast_on_screen(self.rgb("TOKYO_COLOUR"),
                                                   self.TOKYO_ROW_ON_SCREEN), 4.5)

    def test_a_translucent_card_has_no_named_surface(self):
        # the surface keeps its alpha, so derive() falls back to the ink
        self.assertTrue(self.checks["TRANSLUCENT_SURFACE"].startswith("#"))
        self.assertEqual(self.rgb("TRANSLUCENT_COLOUR"), self.LATTE_INK)
