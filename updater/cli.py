import argparse
import bootstrap
from collections import Counter
import json
import shutil
import subprocess
import sys
import textwrap

from .paths import CONFIG
from . import dashboard, checks, findings, inventory, lifecycle, planner, sessions, settings, terminal


def display(report, *, verbose=False):
    checking = report["mode"] in ("check", "preflight")
    width = max(24, shutil.get_terminal_size().columns - 1)
    title = "HEALTH" if report["mode"] == "check" else report["mode"].upper()
    print(terminal.style(f"{report['node']}  /  {title}", "1"))
    if not report["items"]:
        print("No matching guests.")
        return
    name_width = max(6, *(len(r["name"]) for r in report["items"]))
    id_width = max(2, *(len(str(r["id"] or "-")) for r in report["items"]))
    labels = {"passed": "pass", "failed": "fail"} if checking else {}
    states = [labels.get(r["status"], r["status"]) for r in report["items"]]
    state_width = max(5, *map(len, states))
    via_colors = terminal.VIA if checking else {}
    state_colors = {"pass": "1;32", "fail": "1;31"} if checking else {}

    def cell(value, size, code):
        return (terminal.style(value, code) if code else value) + " " * (size - len(value))

    def prefix(name, ident, via, state, *, header=False):
        target = cell(name, name_width, "1" if checking and not header else None)
        route = cell(via, 5, via_colors.get(via))
        status = cell(state, state_width, state_colors.get(state))
        return f"{target}  {ident:>{id_width}}  {route}  {status}  "

    if checking:
        details = ["" if row["status"] in ("passed", "stopped", "disabled")
                   else row.get("detail", "").strip() for row in report["items"]]
        label = "DETAIL" if any(details) else ""
    else:
        details = [row["impact"] for row in report["items"]]
        label = "POSSIBLE INTERRUPTION"

    base = prefix("TARGET", "ID", "VIA", "STATE", header=True)
    heading = (base + label).rstrip()
    stacked = len(heading) > width
    if not stacked:
        print(terminal.style(heading, "36"))
    for item, detail, state in zip(report["items"], details, states):
        via = item["transport"]
        if stacked:
            print()
            print(terminal.field("Target", item["name"], value_code="1" if checking else None))
            route = terminal.field("ID / Via", f"{item['id'] or '-'} / {via}")
            print(route.removesuffix(via) + cell(via, len(via), via_colors.get(via)))
            print(terminal.field("State", state, value_code=state_colors.get(state)))
            if detail:
                print(terminal.field("Detail" if checking else "May interrupt", detail))
        else:
            left = prefix(item["name"], item["id"] or "-", via, state)
            lines = textwrap.wrap(detail, width=width-len(base), break_on_hyphens=False) if detail else [""]
            print((left + lines[0]).rstrip())
            for line in lines[1:]:
                print(" " * len(base) + line)
        if verbose and "health" in item:
            rows = item["health"]["checks"]
            print(f"    {sum(row['ok'] for row in rows)}/{len(rows)} checks passed")
            for row in rows:
                result = "PASS" if row["ok"] else "FAIL"
                text = row["name"] + ("  " + row["reason"] if "reason" in row else "")
                line = textwrap.fill(text, width=width, initial_indent="    " + result + "  ",
                                     subsequent_indent=" " * 10, break_on_hyphens=False)
                print(terminal.style(line, "32" if row["ok"] else "1;31"))
        if report["mode"] == "plan" and item["status"] == "planned":
            print(textwrap.fill(planner.scope(item), width=width, initial_indent="    ",
                                subsequent_indent="    ", break_on_hyphens=False))
    counts = Counter(states)
    print("\n" + ", ".join(f"{n} {s}" for s, n in counts.items()))
    if report["mode"] == "plan":
        print(textwrap.fill("Expected work from inventory. Connectivity and health unverified.", width))
    if report["error"]:
        print(report["error"], file=sys.stderr)


def build_parser(parser_class=argparse.ArgumentParser):
    parser = parser_class(
        prog="labctl", allow_abbrev=False,
        usage="%(prog)s COMMAND [TARGET ...] [OPTIONS]",
        description="Labctl. Only update can start maintenance.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Targets
  host       Proxmox host only
  guests     All eligible guests
  NAME ...   One or more inventory names

Use labctl COMMAND --help for options.
labctl update selects the host and all eligible guests by default.""")
    commands = parser.add_subparsers(prog=parser.prog, dest="action", title="Commands", metavar="COMMAND")

    def add(name, summary, *, targets=None, group=False, machine=True, note=None):
        cmd = commands.add_parser(name, help=summary, description=summary, epilog=note,
                                  allow_abbrev=False)
        if targets:
            cmd.add_argument("targets", metavar="TARGET", nargs="*",
                             help=targets)
        if group:
            cmd.add_argument("--group", choices=planner.GROUPS, help="filter guests instead of naming targets")
        if machine:
            cmd.add_argument("--json", action="store_true", help="emit machine-readable results")
        return cmd

    review = add("review", "Compare guest code and show proposed file digests", machine=False)
    review.add_argument("name", metavar="NAME")
    pull = add("capture", "Review guest files for the private Git mirror",
               targets="guest names (default: all guests)", machine=False)
    pull.add_argument("--dry-run", action="store_true", help="review without writing")
    add("update", "Start or rejoin interactive maintenance", machine=False,
        targets="host, guests or one or more distinct guest names",
        note="With no target, update the host then eligible guests. Host runs refresh APT before confirmation. Reboots require separate approval.")
    scope = "host, guests or guest names (default: host and guests)"
    plan = add("plan", "Preview work and possible interruptions", targets=scope, group=True)
    plan.add_argument("--packages", action="store_true", help="simulate APT using cached indexes")
    add("list", "List inventory without querying guests", targets=scope, group=True)
    add("preflight", "Check maintenance readiness without starting updates", targets=scope, group=True)
    health = add("health", "Check connectivity and service readiness", targets=scope, group=True)
    health.add_argument("-v", "--verbose", action="store_true", help="show each service check and reason")
    add("pending", "Inspect reboot flags, cached APT candidates and holds", targets=scope, group=True)
    history = add("history", "Review recorded runs", targets="optional target names")
    filters = history.add_mutually_exclusive_group()
    filters.add_argument("--boots", action="store_true", help="show post-boot reports instead of runs")
    filters.add_argument("--priority", choices=(*findings.LEVELS, "unclassified"),
                         help="filter by highest recorded finding priority")
    monitor = add("monitor", "Manage scheduled health checks", machine=False)
    monitor.add_argument("operation", choices=("status", "enable", "disable", "test"))
    tools = add("self", "Manage Labctl releases independently of maintenance", machine=False)
    modes = tools.add_subparsers(dest="operation", required=True)
    modes.add_parser("check", help="check for a newer published release now", allow_abbrev=False)
    modes.add_parser("version", help="show revision and release version")
    bootstrap.options(modes.add_parser("update", help="verify and install a published GitHub release", allow_abbrev=False))
    uninstall = modes.add_parser("uninstall", help="remove managed host files and keep site data", allow_abbrev=False)
    uninstall.add_argument("--dry-run", action="store_true", help="preview removal without changes")
    rollback = modes.add_parser("rollback", help="activate the previous local release", allow_abbrev=False)
    bootstrap.output_options(rollback)
    rollback.add_argument("--dry-run", action="store_true")
    add("version", "Show the installed revision and configuration path", machine=False)
    add("status", "Show the managed maintenance session")
    add("attach", "Reconnect without starting maintenance", machine=False)
    return parser


def main(root, args=None, *, managed=False):
    from . import notices

    def invoke(run, options=None):
        return notices.interactive(root, options, managed, run)

    # argparse prints help and exits before dispatch. Subparsers inherit
    # the same parser class, including nested commands such as self update.
    class Parser(argparse.ArgumentParser):
        def print_help(self, file=None):
            show = super().print_help
            return invoke(lambda: show(file))

    parser = build_parser(Parser)
    opt = parser.parse_args(args)
    action = opt.action
    if action is None:
        parser.print_help()
        return 0
    if getattr(opt, "group", None) and opt.targets:
        parser.error("--group cannot be combined with targets")
    if action == "history" and opt.boots and opt.targets:
        parser.error("--boots cannot be combined with targets")
    if action == "health" and opt.verbose and opt.json:
        parser.error("--json already includes all health details, omit --verbose")
    if action == "update" and "host" in opt.targets and opt.targets != ["host"]:
        print("Use host alone or omit targets for combined maintenance.", file=sys.stderr)
        return 2
    return invoke(lambda: execute(root, opt, managed), opt)


def execute(root, opt, managed):
    action = opt.action
    from contextlib import ExitStack
    from .execution import deployment_guard
    lifecycle.reset_cache()
    stack = ExitStack()
    try:
        if action == "self" and opt.operation == "uninstall":
            from scripts import uninstall
            return uninstall.run(opt.dry_run)
        stack.enter_context(deployment_guard("/opt/labctl"))
        if action == "monitor":
            from . import monitor
            return monitor.manage(opt.operation)
        if action == "self":
            if opt.operation == "check":
                from .notices import check
                return check(root)
            if opt.operation == "update":
                return bootstrap.update(opt)
            if opt.operation == "rollback":
                cmd = ["/usr/bin/python3", "-IB", str(root/"scripts/install.py"), "--rollback"]
                if opt.dry_run:
                    cmd.append("--dry-run")
                if opt.verbose:
                    cmd.append("--verbose")
                return subprocess.run(cmd).returncode
            action = "version"
        if action == "version":
            marker = root / "REVISION"
            if marker.is_file():
                print("Labctl", marker.read_text().strip())
            else:
                print("Labctl development", subprocess.check_output(
                    ["git","-C",str(root),"rev-parse","--short","HEAD"], text=True).strip())
            if (root/"VERSION").is_file():
                print("Release", (root/"VERSION").read_text().strip())
            print("Inventory", CONFIG)
            return 0
        if action == "status":
            return sessions.status(opt.json)
        if action == "attach":
            return sessions.attach()
        if action == "history":
            if opt.boots:
                from . import postboot
                postboot.display(opt.json)
            else:
                from . import history, single
                history.display(single.LOG_DIR, opt.json, targets=opt.targets, priority=opt.priority)
            return 0
        # The installer also invokes list --json before switching releases.
        # Keep attach, status, history and repair operations independent.
        if action in ("list", "plan", "health", "preflight"):
            settings.limits()
        guests = inventory.load(CONFIG)
        if action == "review":
            from . import review
            return review.show(guests, opt.name)
        if action == "capture":
            from . import capture
            return capture.run(guests, opt.targets, opt.dry_run)
        if action == "update":
            if managed:
                from . import single
                return single.run_targets(guests, opt.targets, on_confirm=lambda: sessions.phase("running"))
            return sessions.start(root, guests, *opt.targets)
        if opt.group:
            guests = list(filter(planner.GROUPS[opt.group], guests))
        report = planner.plan(guests, ["guests"] if opt.group else opt.targets, action == "list")
        complete = True
        packages = action == "plan" and opt.packages
        if packages:
            from . import apt_preview
            complete = apt_preview.apply(report, guests)
        if action == "pending":
            from . import pending
            return pending.report(report, guests, opt.json)
        if action in ("health", "preflight"):
            with dashboard.Dashboard(report, action.upper(), machine=opt.json) as board:
                checks.apply(report, guests, services=action == "health", progress=board.set)
        if opt.json:
            print(json.dumps(report, indent=2))
        else:
            display(report, verbose=action == "health" and opt.verbose)
            if packages:
                apt_preview.display(report)
        return int(not complete or bool(report["error"]) or any(
            row["status"] in ("unknown", "mismatch", "blocked", "failed") for row in report["items"]))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if isinstance(error, BrokenPipeError) and not sys.stdout.isatty():
            raise  # The CLI entry point handles closed output pipes and final flushes.
        print(f"Updater error: {error}", file=sys.stderr)
        return 2
    finally:
        stack.close()
