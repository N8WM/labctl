"""Transient terminal view. Workers publish states and never draw frames."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
import shutil
import sys
import threading
import time

from . import terminal

ENTER = "\033[?1049h\033[?25l"
LEAVE = "\033[?25h\033[?1049l"
SPINNER = "|/-\\"
UPDATE_FPS = 8
ACTIVE = {"checking", "preflight", "updating", "verifying"}
LABELS = {"succeeded": "complete", "passed": "pass", "failed": "fail",
          "not_started": "not started"}
COLORS = {"succeeded": "1;32", "passed": "1;32", "ready": "32", "failed": "1;31",
          "unknown": "1;33", "unavailable": "33", "queued": "2", "blocked": "33",
          "mismatch": "33", "busy": "33", "not_started": "33"}


@dataclass(frozen=True)
class Row:
    name: str
    ident: str
    via: str
    state: str
    start: float | None = None
    duration: float | None = None
    value: str = ""


def clock(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes:02}:{seconds:02}"


def fit(text, size):
    return text if len(text) <= size else text[:max(0, size-1)] + "~"


class Dashboard:
    def __init__(self, plan, phase, *, stop=None, machine=False):
        self.phase, self.node = phase, plan["node"]
        self.stop = stop
        self.rows = {}
        self.planned = set()
        for item in plan["items"]:
            name, state = item["name"], item["status"]
            if state == "planned":
                self.planned.add(name)
                state = "queued"
            self.rows[name] = Row(name, str(item["id"] or "-"), item["transport"], state)
        self.lock = threading.Lock()
        self.dirty = set()
        self.steps = {}
        self.closed = threading.Event()
        self.connected = True
        self.started = time.monotonic()
        self.live = (not machine and bool(self.planned) and sys.stdout.isatty()
                     and os.environ.get("TERM", "") not in ("", "dumb"))
        self.thread = None
        self.plain = not self.live and phase not in ("HEALTH", "PREFLIGHT") and not machine

    def set(self, name, state, *, value="", duration=None):
        with self.lock:
            old = self.rows[name]
            now = time.monotonic()
            start = old.start
            if state in ACTIVE and start is None:
                start = now
            if duration is None and start is not None and state not in ACTIVE:
                duration = now - start
            if state != old.state:
                self.dirty.discard(name)
                self.steps.pop(name, None)
            self.rows[name] = Row(name, old.ident, old.via, state, start, duration, value)
            if self.plain and (old.state == "queued" or state not in ACTIVE):
                self._write(f"  {name}  {LABELS.get(state, state)}\n")

    def activity(self, name):
        """Coalesce chunks per target until the next draw. Never queue frames."""
        if self.live:
            with self.lock:
                if self.rows[name].state == "updating":
                    self.dirty.add(name)

    def prepare(self, name, probe, *args):
        self.set(name, "checking")
        result = probe(*args)
        estimate = result[0]
        if "error" in estimate:
            self.set(name, "unavailable")
        else:
            self.set(name, "ready", value=str(estimate["upgraded"]))
        return result

    def record_preparation(self, plan):
        """Copy completed timings after all probes join, before confirmation."""
        for item in plan["items"]:
            elapsed = self.rows[item["name"]].duration
            if elapsed is not None:
                item["preparation_seconds"] = round(elapsed, 3)

    def frame(self, width, height=None):
        with self.lock:
            rows = list(self.rows.values())
            for name in self.dirty:
                self.steps[name] = (self.steps.get(name, 0) + 1) % len(SPINNER)
            self.dirty.clear()
            steps = self.steps.copy()
        now = time.monotonic()
        final = height is None
        done = sum(r.name in self.planned and r.state not in ACTIVE and r.state != "queued"
                   for r in rows)
        count = f"{done}/{len(self.planned)}"
        title = f"{self.phase}  {count}  {clock(now-self.started)}"
        if final:
            title = f"{self.phase}  {clock(now-self.started)}"
        elif self.stop:
            title = "Stopping after current job  " + count
        if len(title) + len(self.node) + 7 <= width:
            title = f"{self.node}  /  {title}"
        lines = [terminal.style(fit("  " + title, width), "1")]
        if not final and height < 2:
            return lines
        # Prefer active rows when the terminal is too short for the inventory.
        limit = len(rows) if final else max(1, height-2)
        if len(rows) > limit:
            hint = f"  +{len(rows)-limit} hidden"
            if len(title)+len(hint)+2 <= width:
                lines[0] += terminal.style(hint, "2")
            ranked = sorted(range(len(rows)), key=lambda i: (
                0 if rows[i].state in ACTIVE else 1 if rows[i].state == "queued" else 2, i))
            rows = [rows[i] for i in sorted(ranked[:limit])]
        tick = SPINNER[int((now-self.started)*4) % len(SPINNER)]
        cells = []
        for r in rows:
            label = LABELS.get(r.state, r.state)
            if r.state in ACTIVE:
                symbol = SPINNER[steps.get(r.name, 0)] if r.state == "updating" else tick
                label = symbol + " " + label
            elif self.phase == "UPDATE" and r.value:
                label += " " + r.value
            seconds = r.duration
            if seconds is None and r.start is not None:
                seconds = now - r.start
            value = r.value if self.phase == "PREPARING" else (
                f"{seconds:.1f}s" if seconds is not None else "")
            cells.append((r.name, r.ident, r.via, label, value))
        labels = ("TARGET", "ID", "VIA", "STATE", "UPGRADES" if self.phase == "PREPARING" else "TIME")
        sizes = [max(map(len, col)) for col in zip(labels, *cells)]
        if not final:
            # Reserve space for later transitions and the full inventory.
            sizes[0] = max(sizes[0], max(map(len, self.rows), default=0))
            sizes[1] = max(sizes[1], 3)
            sizes[2] = max(sizes[2], 5)
            sizes[3] = max(sizes[3], 15 if self.phase == "UPDATE" else 11)
            sizes[4] = max(sizes[4], 7)
        cols = [0,1,2,3,4]
        for optional in (1,2,4):
            if sum(sizes[i]+2 for i in cols) <= width:
                break
            cols.remove(optional)
        room = width - 2*len(cols) - sum(sizes[i] for i in cols[1:])
        if final and room < sizes[0]:
            for name, ident, via, label, value in cells:
                lines.append(terminal.field("Target", name, value_code="1"))
                lines.append(terminal.field("State", (label + "  " + value).rstrip()))
            return lines
        sizes[0] = max(1, min(sizes[0], room))
        def line(values, row=None):
            parts = []
            for i in cols:
                raw = fit(values[i], sizes[i])
                pad = " " * (sizes[i]-len(raw))
                if row:
                    code = {0:"1", 2:terminal.VIA.get(row.via),
                            3:COLORS.get(row.state, "36" if row.state in ACTIVE else None)}.get(i)
                    if code and raw:
                        raw = terminal.style(raw, code)
                parts.append(pad+raw if i in (1,4) else raw+pad)
            return ("  " + "  ".join(parts)).rstrip()
        if sizes[0] < len(labels[0]):
            for name, ident, via, label, value in cells:
                lines.append(fit(f"{fit(name, max(1,width-len(label)-1))} {label}", width))
        else:
            if final or height >= 3:
                lines.append(terminal.style(line(labels), "36"))
            lines.extend(line(c, r) for c,r in zip(cells, rows))
        return lines

    def _write(self, text):
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except (OSError, ValueError):
            self.connected = False

    def _render(self):
        previous = []
        size = None
        while self.connected and not self.closed.is_set():
            w, h = shutil.get_terminal_size()
            lines = self.frame(max(1, w-1), max(1, h))
            changes = []
            if size != (w, h):
                previous = []
                changes.append("\033[2J")
                size = (w, h)
            for i in range(max(len(previous), len(lines))):
                text = lines[i] if i < len(lines) else ""
                if i >= len(previous) or previous[i] != text:
                    changes.append(f"\033[{i+1};1H\033[2K" + text)
            if changes:
                self._write("".join(changes))
            previous = lines
            self.closed.wait(1 / UPDATE_FPS if self.phase == "UPDATE" else .25)

    def __enter__(self):
        if self.live:
            self._write(ENTER)
            try:
                self.thread = threading.Thread(target=self._render, daemon=True)
                self.thread.start()
            except BaseException:
                self._write(LEAVE)
                raise
        elif self.plain and self.planned:
            self._write(f"  {self.phase}  {len(self.planned)}\n")
        return self

    def __exit__(self, *exc):
        if self.thread:
            self.closed.set()
            try:
                self.thread.join()
            finally:
                self._write(LEAVE)


@contextmanager
def updates(plan, tasks, stop):
    with Dashboard(plan, "UPDATE", stop=stop) as board:
        for task in tasks.values():
            task.board = board
        yield board
    if not board.connected:
        return
    failed = [t for t in tasks.values() if t.outcome != 0]
    print()
    if len(tasks) > 1 or len(plan["items"]) > 1:
        print("\n".join(board.frame(max(24, shutil.get_terminal_size().columns-1))))
        print(terminal.style(f"\n  {len(tasks)-len(failed)}/{len(tasks)} succeeded", "1"))
    else:
        row = next(iter(board.rows.values()))
        result = row.state.replace("_", " ") + (" " + row.value if row.value else "")
        if row.duration is not None:
            result += f"  {row.duration:.1f}s"
        print(terminal.style("  Update " + result, "1;31" if failed else "1;32"))
    if stop:
        print("  Interrupt received. No further work will be started.")
    for task in tasks.values():
        name = task.target.name
        if not task.logging_ok or task.record.warning:
            print(terminal.style(f"  {name}  Log error or incomplete run history.", "1;31"))
        if board.rows[name].state == "unknown":
            print(f"  {name}  Completion unverified. Inspect before retrying.")
        for alert in task.alerts:
            print(terminal.notice(alert, target=name if task.batch else "", details=False))
    if failed:
        for task in failed:
            if board.rows[task.target.name].state != "not_started":
                print(terminal.field("Log", str(task.record.job / "output.log")))
