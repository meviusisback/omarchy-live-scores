"""Panel fetch policy: bar data live, panel data open-gated and epoch-checked.

Panel.qml cannot be instantiated outside the Omarchy shell, so these tests
pin the wiring that implements the split: the board poll feeds the bar always,
summary/teams start only when open, settings changes mark the panel dirty, and
a completion after close cannot write panel state.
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


if __name__ == "__main__":
    unittest.main()
