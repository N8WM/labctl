"""Only exercise a simulated selection screen. No guest access."""
from contextlib import ExitStack
import curses
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from updater import reboot_review as ui


class Selection(unittest.TestCase):
    def setUp(self):
        self.items = tuple(ui.Candidate(f"guest{i}", i, "offline") for i in range(10))
        stack = ExitStack()
        self.addCleanup(stack.close)
        use = stack.enter_context
        use(patch.dict(os.environ, TERM="xterm"))
        use(patch.object(sys, "stdout", io.StringIO()))
        use(patch.object(sys.stdout, "isatty", return_value=True))
        use(patch.object(sys.stdin, "isatty", return_value=True))
        self.answer = use(patch("builtins.input"))
        self.screen = Mock()
        self.screen.getmaxyx.return_value = (8, 42)
        self.tui = use(patch.object(curses, "wrapper", side_effect=lambda fn, items:fn(self.screen,items)))

    def test_all(self):
        self.answer.return_value = "a"
        self.assertEqual(ui.review(self.items), self.items)
        self.tui.assert_not_called()

    def test_none_skips_checklist(self):
        for choice in ("", " ", "n", "N", "no", "none", EOFError(), KeyboardInterrupt()):
            self.answer.side_effect = [choice]
            self.assertFalse(ui.review(self.items))
        self.tui.assert_not_called()

    def test_yes_cannot_approve_all(self):
        self.answer.side_effect = ["y", "yes", ""]
        self.assertFalse(ui.review(self.items))
        self.assertEqual(self.answer.call_count, 3)
        self.tui.assert_not_called()

    def test_highlight_is_not_selection(self):
        self.answer.return_value = "s"
        self.screen.getch.side_effect = [curses.KEY_DOWN, 10]
        self.assertFalse(ui.review(self.items))
        self.answer.assert_called_once()

    def test_scroll_toggle_and_review(self):
        self.answer.side_effect = ["select","yes"]
        self.screen.getch.side_effect = [32,32,curses.KEY_DOWN,32]+[curses.KEY_DOWN]*10+[32,10]
        self.assertEqual(ui.review(self.items), (self.items[1], self.items[-1]))

    def test_no_approval(self):
        for end in ("", "n", EOFError(), KeyboardInterrupt()):
            self.answer.side_effect = ["S", end]
            self.screen.getch.side_effect = [32,10]
            self.assertFalse(ui.review(self.items))

    def test_cancel(self):
        self.answer.return_value = "s"
        for key in (27,3,4,-1,curses.error()):
            self.screen.getch.side_effect = [32,key]
            self.assertFalse(ui.review(self.items))

    def test_empty_duplicate_or_noninteractive(self):
        self.assertFalse(ui.review([]))
        self.assertFalse(ui.review(self.items*2))
        with patch.object(sys.stdin,"isatty",return_value=False):
            self.assertFalse(ui.review(self.items))
        self.answer.assert_not_called()

    def test_single(self):
        self.answer.return_value = "n"
        self.assertFalse(ui.review(self.items[:1]))
        self.tui.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
