"""Pure severity policy for structured evidence. No transport or database reads."""
from dataclasses import dataclass
from . import lifecycle

LEVELS = ("urgent", "warning", "info")


def new_kernel(sample):
    kernel = sample.get("kernel")
    return isinstance(kernel, dict) and kernel.get("state") == "newer"


def classify(target, sample):
    """Classify a snapshot or the final sample of a trial exactly once."""
    info, pkg, flag = (sample.get(k) for k in ("lifecycle", "packages", "flag"))
    rows = []

    def add(category, severity, status, **details):
        rows.append(dict(target=target, category=category, severity=severity,
                         status=status, **details))

    if info is None and pkg is None and flag is None and not new_kernel(sample):
        add("observation", "warning", "unavailable")
        return rows

    info = info or {}
    status = info.get("status", "unknown")
    if status == "expired":
        level = "urgent"
    elif status in ("expiring", "unknown") or info.get("freshness") == "unknown":
        level = "warning"
    else:
        level = "info"
    add("os_lifecycle", level, status, days_remaining=info.get("days_left"))
    add("reboot", "info" if flag is False else "warning",
        {True: "pending", False: "absent", None: "unknown"}[flag])
    if new_kernel(sample):
        add("kernel", "warning", "newer")
    if pkg is None:
        add("packages", "warning", "unknown")
    else:
        attention = bool(pkg["count"] or pkg["hold_count"])
        add("packages", "warning" if attention else "info",
            "review" if attention else "clear",
            newer=pkg["count"], explicit_holds=pkg["hold_count"])
    return rows


def headline(rows):
    """Only display known severity names, including when reading stored JSON."""
    if isinstance(rows, list):
        for level in LEVELS:
            if any(isinstance(r, dict) and r.get("severity") == level for r in rows):
                return level.upper()
    return ""


@dataclass(frozen=True)
class Notice:
    title: str
    items: tuple = ()
    severity: str = "warning"


def reboot_notice(sample, change):
    if sample.get("flag") is True:
        return Notice("Reboot required", tuple(dict.fromkeys(sample.get("reasons") or ())))
    if new_kernel(sample):
        return Notice("Reboot recommended (newer kernel)")
    return Notice("Reboot status unverified" if change != "previously pending, unverified"
                  else "Reboot previously pending, now unverified")


def alerts(rows, sample, reboot):
    """Render live warnings from validated observations. Never parse service output."""
    messages = []
    for row in rows:
        if row["severity"] == "info":
            continue
        category = row["category"]
        if category == "observation":
            text = "Final checks unavailable" + (". Reboot previously pending, now unverified" if "previously" in reboot else "")
        elif category == "os_lifecycle":
            text = lifecycle.describe(sample.get("lifecycle")) or "OS lifecycle unknown"
        elif category == "kernel" and sample.get("flag") is not False:
            continue  # Already covered by the reboot notice.
        elif category in ("reboot", "kernel"):
            messages.append(reboot_notice(sample, reboot))
            continue
        elif category == "packages":
            text = package_alert(sample.get("packages"))
        else:
            continue
        messages.append(Notice(text, severity=row["severity"]))
    return messages


def package_alert(pkg):
    if pkg is None:
        return "Package status unknown"
    parts = []
    for count, title, names in (
        (pkg["count"], "newer", [item[0] for item in pkg["newer"]]),
        (pkg["hold_count"], "explicit holds", pkg["holds"]),
    ):
        if count:
            names = ", ".join(names[:3]) + (" ..." if count > 3 else "")
            parts.append(f"{count} {title} ({names})")
    return "APT: " + " | ".join(parts)
