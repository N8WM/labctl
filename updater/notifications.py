"""Shared Labctl mail. Only the managed workflows decide when to send it."""
from dataclasses import dataclass
from email.message import EmailMessage
from html import escape
import subprocess


SEND_TIMEOUT = 10


@dataclass(frozen=True)
class Issue:
    name: str
    reason: str
    checks: tuple = ()
    progress: str = ""


def failed_checks(receipt):
    return tuple(row["name"] + (" — " + row["reason"] if row.get("reason") else "")
                 for row in receipt.get("checks", []) if not row["ok"])


REASONS = {
    "unverified": "Labctl could not confirm a new boot.",
    "interrupted": "The reboot outcome could not be verified.",
    "kernel_mismatch": "The guest booted a different kernel than expected.",
    "flag_pending": "The guest still requests a reboot.",
    "unready": "The guest restarted, but recovery checks did not pass.",
    "service check failed": "Service checks failed.",
    "not running": "The guest did not start.",
    "unreachable": "Labctl could not reach the guest.",
    "probe timed out": "The health check timed out.",
}


def recovery(node, total, issues, *, startup=False, error="", post_update=False):
    count = len(issues)
    label = "Host startup recovery" if startup else "Guest reboot recovery"
    command = "labctl history --boots" if startup else "labctl history"
    subject = f"{count} guests need attention" if count != 1 else "1 guest needs attention"
    unit = "guest"
    if post_update:
        label = "Post-update health"
        unit = "target"
        subject = f"{count} targets need attention" if count != 1 else "1 target needs attention"
    if not count:
        subject = "Startup report needs attention"
    summary = node
    if count:
        summary += f" · {count} of {total} {unit}s failed verification" if total != 1 else f" · 1 {unit} failed verification"
    return render(subject, label, summary, command, issues, error)


def monitoring(node, issues):
    up = sum(item.reason == "recovered" for item in issues)
    down = len(issues) - up
    counts = []
    if down:
        counts.append(f"{down} outage" + ("s" if down != 1 else ""))
    if up:
        counts.append(f"{up} recover" + ("ies" if up != 1 else "y"))
    subject = ", ".join(counts)
    return render(subject, "Scheduled health", node + " · " + subject,
                  "labctl monitor status", issues)


def monitor_notice(node, operation, scheduled=None):
    if operation == "test":
        subject = "Monitoring email test"
        message = "Test only. Monitoring settings and incident history are unchanged."
    elif operation == "enable":
        subject = "Monitoring enabled"
        message = (f"Next scheduled check at {scheduled}."
                   if scheduled else "Check the timer for the next scheduled run.")
    else:
        subject = "Monitoring disabled"
        message = "Scheduled health alerts have stopped."
    return render(subject, "Scheduled health", f"{node} · {message}",
                  "labctl monitor status", ())


def render(subject, label, summary, command, issues, error=""):
    plain = [label, summary]
    rich = ['<div style="font-family:system-ui,sans-serif;font-size:16px;line-height:1.45;max-width:36em">',
            f'<h2 style="font-size:20px;margin:0">{label}</h2>',
            f'<div style="margin-top:4px">{escape(summary)}</div>']
    if error:
        plain.extend(["", error])
        rich.append(f"<p><strong>{escape(error)}</strong></p>")
    for issue in issues:
        reason = REASONS.get(issue.reason, issue.reason.capitalize() + ".")
        if issue.progress:
            reason += " " + issue.progress
        plain.extend(["", issue.name, reason])
        color = "#33966b" if issue.reason == "recovered" else "#d58a27"
        rich.extend([f'<div style="margin-top:20px;padding-left:12px;border-left:3px solid {color}">',
                     f"<strong>{escape(issue.name)}</strong><br>{escape(reason)}"])
        if issue.checks:
            plain.append("Last failed checks")
            rich.append('<div style="margin-top:6px">Last failed checks</div><ul style="margin:0;padding-left:20px">')
            for check in issue.checks:
                plain.append("- " + check)
                rich.append(f"<li>{escape(check)}</li>")
            rich.append("</ul>")
        rich.append("</div>")
    plain.extend(["", f"Run {command} for details."])
    rich.append(f'<p style="margin-top:22px">Run <code>{command}</code> for details.</p></div>')
    mail = EmailMessage()
    mail["To"] = "root"
    mail["Subject"] = "[Labctl] " + subject
    mail.set_content("\n".join(plain), cte="quoted-printable")
    mail.add_alternative("\n".join(rich), subtype="html", cte="quoted-printable")
    return mail


def send(mail):
    subprocess.run(["/usr/sbin/sendmail", "-i", "root"], input=mail.as_bytes(),
                   check=True, timeout=SEND_TIMEOUT)
