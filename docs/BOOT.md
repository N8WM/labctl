# Guest checks after Proxmox starts

When enabled, the systemd timer fires once per host boot, no sooner than 30 seconds
after boot. The oneshot service starts after pve-guests.service. It runs
directly from /opt/labctl/current, independently of tmux and interactive
updates. Check timer enablement with `systemctl is-enabled homelab-postboot.timer`. No daemon stays running.

The check covers enabled inventory guests configured for Start at Boot.
An expected guest which is stopped counts as missing. Nothing starts,
reboots, repairs or updates guests. A VM migration, identity mismatch or
unavailable configuration can prevent verification.

Up to four probes run at once. The [shared retry policy](PREVIEW.md#automatic-health-retries)
schedules unfinished guests after 5, 10, 20,
then 30 seconds between attempts. Each attempt has 75 seconds, bounded by
a shared five-minute window. Completed guests leave the queue. History
and mail processing have an additional short systemd allowance.

A running guest, observed boot ID over its management transport, and
successful application checks are separate milestones. The report keeps
the last observed boot ID and the first attempt completion time at which
each stage was seen, in seconds from the start of monitoring. A later
timeout preserves earlier evidence. Configured checks require the same
boot ID on both sides of a successful probe. Seeing an ID alone cannot
prove a restart relative to a previous host boot.

## Host reboot history

After saving the boot report, Labctl tries to link it to a successful local
host run with one recorded intent or request for the preceding boot ID.
Both maintenance observations must agree with that ID. The next boot ID
must differ and match the report filename and contents. The system journal
must show consecutive boots, anchored at the current kernel boot ID.

A conservative 15-minute window applies separately from the decision to the
first journal entry of the next boot and from that entry to the report start.
Long outages, missing journals, clock changes and ambiguous runs may leave
a request unverified. A link documents the transition, not its cause.
Guest readiness is reported separately. Reachable-only guests do not count
as ready. A partial report remains visible even when startup checks fail.

Reconciliation examines up to 21 journal boots and the retained reports
under the maintenance lock. Later recordings can retry missing links.
It never requests a reboot or changes startup checks, notification decisions,
the original update result or its priority. Check-only runs and history views
never create evidence. Verified links survive rotation of boot reports.
Incomplete or unresolved recoveries remain protected from routine pruning.

## Operations

- `labctl history --boots` shows the most recent 20 boot
  reports. Add --json for per-guest attempt counts and observed milestones.
  Reports live under /var/log/homelab-updater/boots, one per host boot ID.
- `/opt/labctl/current/bin/postboot --check` runs one check per guest without saving
  a report or sending notifications. A nonzero exit indicates a problem.
- `journalctl -u homelab-postboot.service -b` shows the current boot summary.
  Unresolved failures generate one message to local root via the configured
  Proxmox forwarding route. A clean run sends nothing.
  Startup uses the [shared recovery email](PREVIEW.md#guest-recovery-email)
  with the expected guest count, observed startup progress and a reminder
  to review `labctl history --boots`. A report error can trigger a message
  even when no guest failures are known.
- `systemctl disable --now homelab-postboot.timer` disables future runs.
  Unit sources live in systemd/. Installed copies live in /etc/systemd/system.
  After changing a unit, reinstall the copy and run systemctl daemon-reload.
  Starting the timer manually after its deadline can immediately run the check.

## Guest health

Start with an inventory entry. The updater checks for /usr/local/bin/health
automatically. There is no health field or script hash to set on Proxmox.
No script means connectivity-only coverage, shown as reachable. If a guest
with a mirrored script loses it, the check reports it missing. A timeout,
broken link, unsafe mode or nonzero exit always fails the service check.

Create a short, read-only executable on the guest. For example, a guest
serving a local web application might use the following script.

```sh
#!/bin/sh
set -eu
systemctl is-active --quiet nginx
curl -fsS --max-time 5 -o /dev/null http://127.0.0.1/health
```

Use root ownership and mode 0755. The file must be regular, at most 1 MiB,
with no symlink, set-ID or group/world write bits. The runner opens the file
once, validates it and executes that same file in the guest. There is no
shell interpolation or execution of the host mirror. Use a shebang, absolute
paths and no arguments. The working directory is /. Avoid relying on the
script filename. Execution is as root inside LXC or as the configured account
on SSH and guest-agent VMs. No new sudo permissions are granted.

Exit zero when ready, nonzero otherwise. No restarts or repairs. Keep checks
short. The guest timeout is 55 seconds with two seconds of termination
grace. The host handles startup retries. If a health script delegates to a
reviewed wrapper, recheck its digest and privileges after wrapper changes.

### Service receipts

Emit one UTF-8 JSON object on stdout. Run independent checks even after a
failure. Give each check a stable, unique name and optionally a brief reason
safe for logs, terminals and notification emails. Never include credentials,
raw responses, tracebacks or command output. For example, a script that
produces this report exits 1.

```json
{
  "version": 1,
  "checks": [
    {"name": "web", "ok": true},
    {"name": "database", "ok": false, "reason": "Local connection refused"}
  ],
  "ok": false
}
```

Use exactly these fields. Only reason is optional. Use 1–32 checks,
printable nonblank names up to 64 characters and reasons up to 160.
Keep both stdout and its Python json.dumps representation within 3072
bytes. The top-level ok must equal all check results combined with AND.
Exit 0 for true and 1 for false. Invalid JSON objects, extra fields,
oversized output and inconsistent results fail validation. Legacy scripts
with empty or plain text stdout still use exit status alone. The adapter
recognizes JSON by an opening brace or bracket and discards stderr.

- `labctl health web --json` returns the receipt
  in items[].health. Replace the name with guests for a fleet report.
  Manual checks do not write run history. A separate preflight can still
  fail even when services are ready.
- `labctl history --boots --json` shows stored boot reports
  with the latest available receipt under `guests.web.health` for a guest named `web`. Boot ID
  changes invalidate older results. Summaries show up to two failures.
- Guest reboot checks append health events to the run's events.jsonl
  with phase before or after when a receipt is available. A transport
  failure or missing script never implies that any service passed.

Use `labctl health web` to check preflight and guest health.
The standalone update command on a guest is unchanged. Reboot eligibility
still requires explicit reboot = "serial" or "parallel" in the inventory
and successful service checks. A new script cannot authorize a reboot.

## Version control and rollback

The guest is authoritative. Capture changes on Proxmox using the following
commands, replacing web with the inventory name or using guests for
the entire running fleet.

```sh
cd /opt/labctl/current
./bin/sync-health web
git -C /etc/labctl/guests status --short
git -C /etc/labctl/guests diff -- web/health
```

Review new files directly because git diff omits untracked files. Keep
credentials and configuration data outside the script. Capture checks the
file type, permissions, transfer digest and simple secret patterns. Inspect
the contents before committing. Capture skips stopped guests, preserves
local edits and never removes missing files, stages, commits or pushes.
The mirror can belong to the private site repository or its own Git repository.

```sh
git -C /etc/labctl/guests add -- web/health
git -C /etc/labctl/guests diff --cached -- web/health
git -C /etc/labctl/guests commit -m "Refresh web health check" -- web/health
```

Before changing a deployed check, preserve its original content, ownership
and permissions. Verify the installed digest before rollback to avoid
overwriting subsequent edits. Restore on the guest, check service readiness
and capture the restored version separately.
