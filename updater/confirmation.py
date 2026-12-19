"""Terminal confirmation for interactive maintenance."""
import io
import os
import shutil
import subprocess
import sys
import textwrap
from contextlib import contextmanager, redirect_stdout


from .terminal import field, style, width


def show_details(render):
    """Render once after preparation has joined all workers."""
    if not sys.stdout.isatty() or os.environ.get("TERM", "") in ("", "dumb"):
        render()
        return
    buf = io.StringIO()
    buf.isatty = lambda: True
    with redirect_stdout(buf):
        render()
    text = buf.getvalue()
    if len(text.splitlines()) >= shutil.get_terminal_size().lines - 2:
        try:
            env = dict(TERM=os.environ["TERM"], PATH="/usr/bin:/bin", LC_ALL="C.UTF-8",
                       LESSSECURE="1", LESSHISTFILE="-")
            if subprocess.run(["/usr/bin/less", "-R"], input=text.encode(), env=env).returncode == 0:
                return
        except OSError:
            pass
    print(text, end="")


def prompt(question, *, default_yes):
    choices = "[Y/n]" if default_yes else "[y/N]"
    sep = " " if len(question) + len(choices) + 4 <= width() else "\n  "
    return "  " + question + sep + style(choices, "1" if default_yes else "1;33") + " "


def confirm(question, *, default_yes, details=None, interrupt=False):
    while True:
        try:
            raw = input(prompt(question, default_yes=default_yes))
        except (EOFError, KeyboardInterrupt):
            if interrupt:
                raise KeyboardInterrupt
            print()
            return False
        if raw == "":
            return default_yes
        answer = raw.strip().lower()
        if details and answer == "d":
            show_details(details)
            continue
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print(style("  Please enter y or n.", "33"))


def header(guest, node):
    host = guest.transport == "local"
    kind = "CT" if guest.transport == "lxc" else "VM"
    title = f"Proxmox host  /  {node}" if host else f"{guest.name}  /  {kind} {guest.id}  /  {node}"
    print()
    print(style(textwrap.fill(title, width=width(), initial_indent="  ",
                              subsequent_indent="  "), "1"))
    if not host:
        for i, action in enumerate(guest.actions or ["Scope unreported"]):
            print(field("Planned work" if i == 0 else "", action, warning=not guest.actions))
    if guest.impact:
        print(field("May interrupt", guest.impact, warning=True))
    print()


@contextmanager
def progress(message="Checking packages..."):
    text = "  " + message
    # Keep the line short enough to erase without cursor escape sequences.
    if len(text) > width():
        text = "  Checking..."
    if not sys.stdout.isatty() or os.environ.get("TERM") == "dumb":
        print(text, flush=True)
        yield
        return
    print(text, end="", flush=True)
    try:
        yield
    finally:
        print("\r" + " " * len(text) + "\r", end="", flush=True)


def packages(result, fresh):
    if not fresh and "error" not in result:
        print(field("Estimate", "Package counts may change"))
    if "error" in result:
        reason = {
            "simulation_failed": "Simulation failed",
            "simulation_warning": "Simulation returned warnings",
            "missing_python_apt": "Missing python3-apt",
            "no_indexes": "No package indexes",
            "unverified": "Unverified package data",
        }.get(result["error"], "Unavailable")
        print(field("APT estimate", reason, warning=True))
    else:
        print()
        titles = ("Upgrades", "New packages", "APT archives")
        values = (str(result["upgraded"]), str(result["added"]),
                  f"{result['archive_bytes']/1_000_000:,.2f} MB")
        sizes = [max(len(a), len(b)) for a,b in zip(titles, values)]
        if 2 + sum(sizes) + 8 <= width():
            for row, code in ((titles, "36"), (values, "1")):
                line = "    ".join(cell.rjust(n) for cell, n in zip(row, sizes))
                print("  " + style(line, code))
        else:
            for label, value in zip(titles, values):
                print(field(label, value))
        if result["added"]:
            print()
            print(field("Additions", ", ".join(result["names"])))
            remaining = result["added"] - len(result["names"])
            if remaining:
                print(field("", f"+ {remaining} more"))
    print()


def batch_preview(items, node):
    """Keep impact visible. Details reuse the same estimates without another probe."""
    common = [a for a in items[0].guest.actions
              if all(a in i.guest.actions for i in items)]
    print()
    print(style("  " + node, "1"))
    for action in common:
        print(textwrap.fill(action, width=width(), initial_indent="  ", subsequent_indent="    "))
    combined = items[0].guest.name == "host"
    rows = []
    for item in items:
        guest, estimate = item.guest, item.estimate
        if "error" in estimate:
            count = "?"
        else:
            count = str(estimate["upgraded"])
            if estimate["added"]:
                count += f" +{estimate['added']}"
            if guest.transport != "local" and not item.receipt:
                count = "~" + count
        impact = guest.impact or ""
        if not guest.actions:
            impact = ("Scope unknown. " + impact).strip()
        archive = "?" if "error" in estimate else f"{estimate['archive_bytes']/1_000_000:,.2f}"
        rows.append((guest.name, str(guest.id) if guest.id is not None else "-", count, archive, impact))
    labels = ("TARGET" if combined else "GUEST", "ID", "APT", "APT MB", "MAY INTERRUPT")
    sizes = [max(map(len, col)) for col in zip(labels, *rows)]
    room = width() - sum(sizes[:4]) - 10
    print()
    for index, (name, number, count, archive, impact) in enumerate([labels, *rows]):
        heading = index == 0
        if room < len(labels[4]):
            if not heading:
                print(textwrap.fill(f"{name} ({number})  APT {count}  {archive} MB", width=width(),
                                    initial_indent="  ", subsequent_indent="    "))
                if impact:
                    print(field("May interrupt", impact, warning=True))
            continue
        left = f"  {name:<{sizes[0]}}  {number:>{sizes[1]}}  {count:>{sizes[2]}}  {archive:>{sizes[3]}}  "
        if heading:
            print(style(left + impact, "1;36"))
            continue
        lines = textwrap.wrap(impact, width=room, break_on_hyphens=False) or [""]
        for part, line in enumerate(lines):
            print((left if not part else " " * len(left)) + (style(line, "33") if line else ""))
    notes = []
    for symbol, meaning in (("~", "estimate"), ("+", "new"), ("?", "unavailable")):
        if any(symbol in row[2] for row in rows):
            notes.append(symbol + " " + meaning)
    varied = any(any(action not in common for action in item.guest.actions) for item in items)
    notes.append("d  details" if combined or not varied else "d  guest-specific tasks")
    print()
    print(style(textwrap.fill("     ".join(notes), width=width(), initial_indent="  ",
                              subsequent_indent="  "), "36"))
