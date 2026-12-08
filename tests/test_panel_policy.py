"""Panel fetch policy: bar data live, panel data open-gated and epoch-checked.

Panel.qml cannot be instantiated outside the Omarchy shell, so these tests
pin the wiring that implements the split: the board poll feeds the bar always,
summary/teams start only when open, settings changes mark the panel dirty, and
a completion after close cannot write panel state.

The bar ink split is pinned the same way. The bar slot draws with the bar's own
contrast-aware colour (barForeground, inherited from Ui/Panel.qml); the theme's
text colour is not it, and on a light bar a glyph drawn with it disappears.
Panel text sits on the panel's own surface and keeps the theme foreground.
"""
import os
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class TestPanelFetchPolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "Panel.qml"), encoding="utf-8") as fh:
            cls.qml = fh.read()

    def test_board_poll_still_updates_the_bar_while_closed(self):
        # The timer calls refresh unconditionally; refresh has no opened gate.
        self.assertIn("onTriggered: root.refresh()", self.qml)
        self.assertIn("function refresh() {\n    if (boardProc.running) return",
                      self.qml)
        # Bar state is assigned before the open/epoch gate in onBoardData.
        bar = self.qml.index("root.liveMatches = data.live")
        gate = self.qml.index("if (!root.opened || panelEpoch !== root.panelEpoch)")
        self.assertLess(bar, gate)

    def test_summary_and_teams_do_not_start_when_closed(self):
        self.assertIn("function refreshSummary() {\n    if (!root.opened) return",
                      self.qml)
        self.assertIn("function runTeams() {\n    if (!root.opened) {", self.qml)

    def test_settings_change_while_closed_marks_dirty_and_refreshes_on_open(self):
        self.assertIn("root.panelDirty = true\n    if (root.opened) root.refresh()",
                      self.qml)
        self.assertNotIn("onFavSettingChanged: root.refresh()", self.qml)
        self.assertIn("if (root.panelDirty) root.refresh()", self.qml)

    def test_completion_after_close_writes_nothing(self):
        self.assertIn("if (!root.opened || root.summaryPanelEpoch !== root.panelEpoch) return",
                      self.qml)
        self.assertIn("if (!root.opened || root.teamsPanelEpoch !== root.panelEpoch) return",
                      self.qml)


class TestBarSlotInk(unittest.TestCase):
    """The bar slot draws with the bar's ink, never with the theme text colour."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "Panel.qml"), encoding="utf-8") as fh:
            cls.qml = fh.read()
        cls.slot = cls.qml[
            cls.qml.index("  Item {\n    id: liveItem"):
            cls.qml.index("  // ------------------------------------------------------- bar: no live")]
        cls.idle = cls.qml[
            cls.qml.index("  BarIconButton {\n    id: idleButton"):
            cls.qml.index("  // ------------------------------------------------------- panel anchor")]

    def test_bar_slot_ink_is_the_bars_own_foreground(self):
        # Inherited from Ui/Panel.qml, which is `bar ? bar.barForeground :
        # Commons.Color.foreground` -- the colour every stock widget draws with.
        # Both marks of the finished/live change are derived from it, against
        # the bar surface, in BarInk.js.
        self.assertIn("readonly property color barDim: MarkStates.dimMark(barForeground, barSurface)",
                      self.qml)
        # The reference file stays byte-identical; the local maths is separate.
        self.assertIn("import \"MarkStates.js\" as MarkStates", self.qml)

    def test_bar_slot_never_reads_the_bars_theme_text_colour(self):
        self.assertNotIn("bar.foreground", self.qml)
        self.assertNotIn("root.foreground", self.slot)
        self.assertNotIn("root.dim", self.slot)
        self.assertIn("root.barForeground", self.slot)
        self.assertIn("root.barDim", self.slot)

    def test_bar_slot_live_mark_is_derived_against_the_bar_surface(self):
        # The theme urgent is chosen against the theme background; the slot's
        # mark is derived against the bar it is drawn on (BarInk.js).
        # Both halves of the reference are here: the surface rule from
        # ente-auth 062144b BarWidget.qml:37-38, and derive() in ActiveMark.js.
        self.assertIn("import \"ActiveMark.js\" as ActiveMark", self.qml)
        self.assertIn("readonly property color barSurface: bar && !bar.transparent "
                      "&& bar.background.a >= 0.99 ? bar.background : \"transparent\"",
                      self.qml)
        self.assertIn("readonly property color barUrgent: ActiveMark.derive(urgent, barForeground, barSurface)",
                      self.qml)
        self.assertNotIn("root.urgent", self.slot)
        self.assertIn("root.barUrgent", self.slot)

    def test_panel_text_keeps_the_theme_foreground(self):
        self.assertIn("readonly property color foreground: Commons.Color.foreground",
                      self.qml)
        self.assertIn("readonly property color dim: Qt.darker(foreground, 1.5)",
                      self.qml)
        # The panel still draws its own text with it.
        panel = self.qml[self.qml.index("  // ------------------------------------------------------- panel anchor"):]
        self.assertIn("color: root.foreground", panel)
        self.assertIn("color: root.dim", panel)

    def test_panel_marks_keep_the_theme_urgent(self):
        # The panel's surface is the one the theme urgent was chosen for.
        panel = self.qml[self.qml.index("  // ------------------------------------------------------- panel anchor"):]
        self.assertIn("color: root.urgent", panel)

    def test_idle_button_inherits_the_bar_ink_instead_of_overriding_it(self):
        # BarIconButton extends WidgetButton, whose foreground is already the
        # bar's; a local colour here would put it back on the theme text colour.
        self.assertNotIn("foreground", self.idle)


if __name__ == "__main__":
    unittest.main()
