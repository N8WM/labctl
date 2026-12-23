"""Optional post-update reboots. A request is never resubmitted."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import subprocess
import sys

from . import backoff, execution, findings, inventory, jobs, notifications, pending, pending_probe, planner, reboot_review, recovery, terminal, transports, settings


@dataclass(frozen=True)
class Target:
    job: object
    profile: dict
    config: tuple
    boot: str
    choice: reboot_review.Candidate


def requested(guest, sample):
    return (sample.get("flag") is True or
            (guest.transport in ("ssh", "qga") and sample.get("flag") is False
             and findings.new_kernel(sample)))


def candidate(job, profiles):
    guest = job.guest
    after = job.observations.get("after", {})
    if not requested(guest, after):
        return None
    profile = profiles.get(guest.name)
    boot = after.get("boot")
    if (job.outcome != 0 or job.record.warning or not job.logging_ok or not job.connected
            or not recovery.enrolled(guest, profile) or not isinstance(boot, str)
            or not pending.BOOT.fullmatch(boot) or job.observations.get("boot_id_changed")):
        print(terminal.field(guest.name, "Manual reboot review required", warning=True))
        return None
    try:
        config = recovery.configuration(guest, job.node)
    except recovery.ERRORS:
        print(terminal.field(guest.name, "Check guest state, tasks and pending changes", warning=True))
        return None
    choice = reboot_review.Candidate(guest.name, guest.id, profile.get("impact", guest.impact))
    return Target(job, profile, config, boot, choice)


def select(tasks):
    if not any(requested(t.guest, t.observations.get("after", {})) for t in tasks):
        return []
    profiles = recovery.profiles()
    targets = [target for job in tasks if (target := candidate(job, profiles))]
    if not targets:
        return []
    host, _ = pending_probe.reboot()
    if host:
        print(terminal.field("Proxmox", "Reboot required", warning=True))
        for target in targets:
            if not target.config[1]:
                print(terminal.field(target.choice.name, "Start at Boot off or unknown", warning=True))
    elif host is None:
        print(terminal.field("Proxmox", "Reboot flag unavailable", warning=True))
    chosen = reboot_review.review([t.choice for t in targets], defer=host is True)
    return [t for t in targets if t.choice in chosen]


def request(guest, boot):
    if guest.transport == "lxc":
        # pct reboot may kill the CT on timeout. Ask its own systemd instead.
        argv = transports.command(guest, ["/bin/sh", "-ec",
            'test "$(systemd-detect-virt --container)" = lxc && '
            'test "$(cat /proc/sys/kernel/random/boot_id)" = "$1" && '
            'test -f /run/reboot-required && exec /usr/bin/systemctl --no-block reboot',
            "guest-reboot", boot], 20)
        timeout = 25
    elif guest.transport in ("ssh", "qga"):
        argv = ["/usr/sbin/qm", "reboot", str(guest.id), "--timeout", "180"]
        timeout = 205
    else:
        raise ValueError("Guest transport required")
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                          start_new_session=True, timeout=timeout).returncode == 0


def recover(target, timeout=backoff.LIMIT):
    job = target.job
    guest = job.guest
    def receipt(doc):
        job.last_failed_checks = notifications.failed_checks(doc)
        job.record.save("health", phase="after", health=doc)

    deadline = backoff.deadline(timeout)
    status = "unverified"
    boot = None
    for _ in backoff.attempts(deadline):
        try:
            current = pending.observe(guest, job.node)
            value = current.get("boot")
            if value and pending.BOOT.fullmatch(value) and value != target.boot:
                if boot and boot != value:
                    return "unverified", None
                boot = value
                status = "unready"
                if recovery.ready(guest, target.profile, before=False, report=receipt):
                    check = pending.observe(guest, job.node)
                    if check.get("boot") == boot:
                        after = job.observations["after"]
                        if findings.new_kernel(after):
                            running = check.get("kernel", {}).get("running")
                            if running and running != after["kernel"]["target"]:
                                return "kernel_mismatch", boot
                            if not running:
                                continue
                        if check.get("flag") is False:
                            return "recovered", boot
                        if check.get("flag") is True:
                            return "flag_pending", boot
        except recovery.ERRORS:
            pass
    return status, boot


def run_one(target, stop):
    job, guest = target.job, target.job.guest
    def defer(reason):
        job.record.reboot("deferred", reason=reason)
        return "deferred", reason
    try:
        if (not recovery.enrolled(guest, target.profile)
                or recovery.configuration(guest, job.node) != target.config):
            return defer("guest configuration changed")
        if not recovery.ready(guest, target.profile, before=True,
                     report=lambda doc: job.record.save("health", phase="before", health=doc)):
            return defer("guest busy or service check failed")
        current = pending.observe(guest, job.node)
        after = job.observations["after"]
        if (current.get("boot") != target.boot or not requested(guest, current)
                or any(current.get(key) != after.get(key) for key in ("flag", "reasons", "kernel"))):
            return defer("boot or reboot request changed")
        active = inventory.load(recovery.CONFIG)
        if (guest not in active or recovery.profiles().get(guest.name) != target.profile
                or recovery.configuration(guest, job.node) != target.config):
            return defer("profile or guest configuration changed")
    except recovery.ERRORS:
        return defer("could not verify guest state")
    if stop:
        return defer("cancelled")
    job.record.reboot("intent", boot_before=target.boot)
    print(terminal.field(guest.name, "Requesting graceful reboot"), flush=True)
    if stop:
        return defer("cancelled")
    # Preserve uncertainty if observation or recording is interrupted after dispatch.
    job.recovery_status = "interrupted"
    try:
        ack = request(guest, target.boot)
    except recovery.ERRORS:
        ack = False
    # Even a missing reply can mean a reboot is underway.
    status, boot = recover(target)
    message = {"recovered": "ready", "unverified": "new boot not verified",
               "kernel_mismatch": "expected kernel did not boot",
               "unready": "recovery check incomplete", "flag_pending": "reboot flag remains"}[status]
    job.recovery_status = status
    job.record.reboot(status, acknowledged=ack, boot_before=target.boot, boot_after=boot)
    return status, message


def waves(targets):
    remaining = {t.choice.name: t for t in targets}
    while remaining:
        ready = [t for t in remaining.values()
                 if not remaining.keys() & set(t.job.guest.reboot_after)]
        if not ready:
            raise ValueError("Circular reboot order")
        size = 1
        if ready[0].profile.get("parallel"):
            for target in ready[1:settings.limits().reboots]:
                if not target.profile.get("parallel"):
                    break
                size += 1
        group = ready[:size]
        for target in group:
            del remaining[target.choice.name]
        yield group


def execute(targets, stop):
    if not targets:
        return 0
    if len({t.choice.vmid for t in targets}) != len(targets):
        raise ValueError("Duplicate reboot targets")
    for target in targets:
        target.job.recovery_status = None
        target.job.last_failed_checks = ()
    try:
        return _execute(targets, stop)
    finally:
        # Workers have joined and the maintenance lock is released, even on cancellation.
        notify_failures(targets)


def notify_failures(targets):
    # Count dispatched requests only. Deferred and cancelled guests have no outcome.
    jobs = [t.job for t in targets if t.job.recovery_status is not None]
    issues = [notifications.Issue(f"{j.guest.name} ({j.guest.id})", j.recovery_status,
                                  j.last_failed_checks)
              for j in jobs if j.recovery_status != "recovered"]
    if not issues:
        return
    try:
        notifications.send(notifications.recovery(jobs[0].node, len(jobs), issues))
    except (OSError, ValueError, subprocess.SubprocessError):
        print("  Could not submit guest recovery email. Check local mail delivery.", file=sys.stderr)


def _execute(targets, stop):
    failed = set()
    with execution.exclusive(jobs.LOCK), ThreadPoolExecutor(max_workers=settings.limits().reboots) as pool:
        for group in waves(targets):
            if stop:
                print("Reboot queue cancelled.")
                return 1
            # Shared control-plane failure blocks the queue. Guest-specific
            # failures are isolated and each later guest has its own checks.
            if not planner.resources():
                raise ValueError("No live Proxmox inventory")
            futures = []
            for target in group:
                blocked = failed.intersection(target.job.guest.reboot_after)
                if blocked:
                    reason = "waiting for " + ", ".join(sorted(blocked))
                    target.job.record.reboot("deferred", reason=reason)
                    failed.add(target.choice.name)
                    print(terminal.field(target.choice.name, reason, warning=True))
                    continue
                print(terminal.field(target.choice.name, "Checking reboot readiness"), flush=True)
                futures.append((target, pool.submit(run_one, target, stop)))
            for target, future in futures:
                status, message = future.result()
                if status != "recovered":
                    failed.add(target.choice.name)
                print(terminal.field(target.choice.name, message, warning=status != "recovered"), flush=True)
    return int(bool(failed))
