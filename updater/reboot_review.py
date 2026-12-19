"""Operator selection only. No guest access, scheduling or reboot commands."""
import curses
from dataclasses import dataclass
import os
import sys

from . import confirmation, terminal


@dataclass(frozen=True)
class Candidate:
    name: str
    vmid: int
    impact: str


def _choose(screen, items):
    selected = set()
    cursor = top = 0
    screen.keypad(True)
    while True:
        height, width = screen.getmaxyx()
        if height < 7 or width < 32:
            return ()
        screen.erase()
        def line(y, text, attr=0):
            screen.addnstr(y, 0, text, width - 1, attr)
        line(0, f"Reboot guests   {len(selected)}/{len(items)} selected", curses.A_BOLD)
        visible = height - 4
        top = min(cursor, max(top, cursor - visible + 1), max(0, len(items) - visible))
        for index in range(top, min(len(items), top + visible)):
            item = items[index]
            mark = "[x]" if index in selected else "[ ]"
            text = f"{mark} {item.vmid}  {item.name}"
            line(1 + index - top, text, curses.A_REVERSE if index == cursor else 0)
        item = items[cursor]
        line(height - 3, item.impact)
        line(height - 2, "Up/Down  Move    Space  Toggle")
        line(height - 1, "Enter  Review    Esc  Cancel")
        key = screen.getch()
        if key in (27, ord("q"), 3, 4, -1):
            return ()
        if key in (curses.KEY_UP, ord("k")):
            cursor = max(0, cursor - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            cursor = min(len(items) - 1, cursor + 1)
        elif key == ord(" "):
            selected.symmetric_difference_update({cursor})
        elif key in (10, 13, curses.KEY_ENTER):
            return tuple(item for i, item in enumerate(items) if i in selected)


def review(eligible, *, defer=False):
    """Return only explicitly selected candidates. Caller must revalidate each one."""
    items = tuple(eligible)
    if (not items or not sys.stdin.isatty() or not sys.stdout.isatty()
            or len({i.vmid for i in items}) != len(items)
            or len({i.name for i in items}) != len(items)):
        return ()
    print()
    for item in items:
        print(terminal.field(item.name, f"{item.vmid}  {item.impact}".rstrip()))
    if defer:
        print(terminal.field("Defer", "Wait for a manual host restart. Nothing scheduled."))
    if len(items) == 1:
        return items if confirmation.confirm(f"Reboot {items[0].name} now?", default_yes=False) else ()
    try:
        prompt = "Reboot [a]ll, [s]elect, or [N]one?"
        if len(prompt) + 3 > terminal.width():
            prompt = "[a]ll [s]elect [N]one?"
        if defer:
            prompt = prompt.replace("[N]one", "[D]efer")
        while True:
            answer = input("  " + prompt + " ").strip().lower()
            if answer in ("", "n", "no", "none") or (defer and answer in ("d", "defer")):
                return ()
            if answer in ("a", "all"):
                return items
            if answer in ("s", "select"):
                break
            print("  Enter a, s or d." if defer else "  Enter a, s or n.")
        if os.environ.get("TERM", "") in ("", "dumb"):
            return ()
        chosen = curses.wrapper(_choose, items)
        if not chosen:
            return ()
        print(terminal.style("  Selected for reboot", "1;33"))
        for item in chosen:
            print(terminal.field(item.name, f"{item.vmid}  {item.impact}".rstrip()))
        return chosen if confirmation.confirm("Reboot selected guests?", default_yes=False) else ()
    except (EOFError, KeyboardInterrupt, curses.error, OSError):
        return ()
