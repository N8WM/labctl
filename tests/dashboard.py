"""Real renderer and simulated targets. No transports, upgrades or reboot calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import io
import os
from pathlib import Path
import re
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from updater import confirmation, dashboard as ui
from updater.guest_job import MaintenanceJob


def plan():
    names = ["host", "document-app", "network-server", "builder", "archived-service"]
    return dict(node="lab", items=[
        dict(name=name, id=i+100 if i else None, transport=via,
             status="planned" if i<4 else "stopped")
        for i,(name,via) in enumerate(zip(names,["local","lxc","ssh","qga","ssh"]))])


@contextmanager
def terminal(tty=True, term="xterm-256color", no_color="1"):
    output = io.StringIO()
    output.isatty = lambda: tty
    with patch.object(sys, "stdout", output), patch.dict(
            os.environ, TERM=term, NO_COLOR=no_color, COLUMNS="90", LINES="20"):
        yield output


class DashboardTests(unittest.TestCase):
    def test_out_of_order_and_skipped(self):
        view = ui.Dashboard(plan(), "HEALTH")
        with ThreadPoolExecutor(max_workers=4) as pool:
            for future in [pool.submit(view.set, n, "checking") for n in view.planned]:
                future.result()
        self.assertIn("0/4",view.frame(80,24)[0])
        view.set("builder","passed")
        view.set("host","failed")
        view.set("builder","passed")
        text = "\n".join(view.frame(80,24))
        self.assertIn("2/4",text)
        self.assertEqual(text.count("checking"),2)
        self.assertIn("stopped",text)
        self.assertLess(text.index("document-app"),text.index("builder"))

    def test_per_target_output_and_silence(self):
        with terminal(), patch.object(ui.time, "monotonic", return_value=10) as now:
            board = ui.Dashboard(plan(), "UPDATE")
            board.set("host", "updating")
            board.set("builder", "updating")
            job = MaintenanceJob.__new__(MaintenanceJob)
            job.target = board.rows["host"]
            job.board, job.log, job.logging_ok = board, io.BytesIO(), True
            job.emit(b"")
            self.assertIn("| updating", board.frame(90, 20)[2])
            for _ in range(100):
                job.emit(b"chunk")
            self.assertEqual(job.log.getvalue(), b"chunk"*100)
            lines = board.frame(90, 20)
            self.assertIn("/ updating", lines[2])
            self.assertIn("| updating", lines[5])
            now.return_value += 9.25
            lines = board.frame(90, 20)
            self.assertIn("/ updating", lines[2])
            self.assertIn("9.2s", lines[2])
            board.activity("builder")
            job.emit(b"again")
            lines = board.frame(90, 20)
            self.assertIn("- updating", lines[2])
            self.assertIn("/ updating", lines[5])

    def test_renderer_caps_bursts_without_replay(self):
        with terminal(), patch.object(ui.time, "monotonic", return_value=0) as now:
            board = ui.Dashboard(plan(), "UPDATE")
            board.set("host", "updating")
            frames = []
            def wait(delay):
                self.assertGreaterEqual(delay, 1/8)
                now.return_value += delay
                frames.append(board.steps.get("host", 0))
                if now.return_value < 1:
                    for _ in range(30):
                        board.activity("host")
                elif now.return_value >= 1.5:
                    board.closed.set()
            board.activity("host")
            with patch.object(board.closed, "wait", side_effect=wait):
                board._render()
            self.assertEqual(frames, [1,2,3,0,1,2,3,0,0,0,0,0])

    def test_non_streaming_states_remain_timed(self):
        with terminal(), patch.object(ui.time, "monotonic", return_value=0) as now:
            for phase, state in (("PREPARING", "checking"), ("HEALTH", "checking"),
                                 ("UPDATE", "preflight"), ("UPDATE", "verifying")):
                board = ui.Dashboard(plan(), phase)
                board.set("host", "updating")
                board.activity("host")
                board.set("host", state)
                self.assertIn("| "+state, board.frame(90, 20)[2])
                now.return_value += .25
                self.assertIn("/ "+state, board.frame(90, 20)[2])

    def test_stable_columns(self):
        board = ui.Dashboard(plan(), "UPDATE")
        first = board.frame(80,24)[1]
        board.set("network-server","updating")
        board.set("builder","verifying")
        board.set("host","failed",value="(exit 100)",duration=1.5)
        lines = board.frame(80,24)
        self.assertEqual(first, lines[1])
        self.assertIn("fail (exit 100)",lines[2])
        self.assertEqual(lines[2].index("fail"),first.index("STATE"))
        self.assertEqual(lines[2].index("1.5s")+4,first.index("TIME")+4)

    def test_preparation_counts(self):
        board = ui.Dashboard(plan(), "PREPARING")
        board.preview("host")
        board.preview("host", {"upgraded": 0})
        board.preview("document-app")
        board.preview("document-app", {"error": "unverified"})
        lines = board.frame(80,24)
        self.assertIn("UPGRADES",lines[1])
        self.assertTrue(lines[2].endswith(" 0"))
        self.assertIn("unavailable",lines[3])
        self.assertIn("2/4",lines[0])

    def test_resize_and_short_window(self):
        board = ui.Dashboard(plan(),"UPDATE")
        board.set("builder","updating")
        board.set("host","failed",value="(exit 100)")
        for w in (8,16,24,36,52,100):
            for h in (1,2,3,5,24):
                lines = board.frame(w,h)
                self.assertLessEqual(len(lines),h)
                self.assertTrue(all(len(x)<=w for x in lines), (w,h,lines))
                if h>=2 and w>=24:
                    self.assertIn("builder","\n".join(lines))
        report = "\n".join(board.frame(24))
        self.assertIn("archived-service",report)
        self.assertIn("exit 100",report)

    def test_health_silent_when_redirected_or_machine(self):
        for tty,term,machine in [(False,"xterm",False),(True,"dumb",False),(True,"xterm",True)]:
            with terminal(tty,term) as out, ui.Dashboard(plan(),"HEALTH",machine=machine) as b:
                b.set("host","checking")
            self.assertEqual(out.getvalue(),"")

    def test_long_details_only(self):
        with terminal(no_color=""), patch.object(confirmation.subprocess,"run") as pager:
            confirmation.show_details(lambda: print("short"))
            pager.assert_not_called()
            pager.return_value.returncode = 0
            confirmation.show_details(lambda: print(ui.terminal.style("detail", "1")+"\nline"*40))
            pager.assert_called_once()
            self.assertIn("-R",pager.call_args.args[0])
            self.assertIn(b"\033[1mdetail",pager.call_args.kwargs["input"])
            self.assertEqual(pager.call_args.kwargs["env"]["LESSSECURE"],"1")

    def test_pager_unavailable(self):
        with terminal() as out, patch.object(confirmation.subprocess,"run",side_effect=FileNotFoundError):
            confirmation.show_details(lambda: print("detail\n"*40))
            self.assertEqual(out.getvalue().count("detail"),40)

    def test_fallback(self):
        with terminal(term="dumb") as out, ui.Dashboard(plan(),"UPDATE") as b:
            self.assertIsNone(b.thread)
        self.assertIn("UPDATE",out.getvalue())
        self.assertNotIn("\033",out.getvalue())

    def test_one_writer_and_cleanup(self):
        for phase in ("PREPARING","UPDATE","HEALTH"):
            with terminal() as out:
                drawn = threading.Event()
                writers = set()
                def write(text):
                    if "TARGET" in text:
                        writers.add(threading.get_ident())
                        drawn.set()
                    return io.StringIO.write(out,text)
                out.write = write
                with self.assertRaises(KeyboardInterrupt):
                    with ui.Dashboard(plan(),phase) as view:
                        self.assertTrue(drawn.wait(3))
                        self.assertEqual(writers,{view.thread.ident})
                        raise KeyboardInterrupt
                self.assertFalse(view.thread.is_alive())
                self.assertTrue(out.getvalue().startswith(ui.ENTER))
                self.assertTrue(out.getvalue().endswith(ui.LEAVE))
                self.assertNotIn("\033[1;",out.getvalue().replace("\033[1;1H",""))

    @patch("updater.dashboard.time.monotonic", return_value=10)
    def test_color_keeps_alignment(self, timer):
        view = ui.Dashboard(plan(),"HEALTH")
        view.set("host","passed")
        view.set("builder","failed")
        with terminal(no_color=""):
            text = "\n".join(view.frame(80,20))
        self.assertIn("\033[1;32mpass",text)
        self.assertIn("\033[1;31mfail",text)
        with terminal():
            self.assertEqual(re.sub(r"\033\[[0-9;]*m","",text),"\n".join(view.frame(80,20)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
