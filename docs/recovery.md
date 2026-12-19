# Reboots and recovery

Use `labctl pending` to check reboot requests and `labctl history --boots`
to review what happened after a host restart. See [reboot order](configuration.md#configure-reboot-order)
to opt guests into reboot review. For a failed package update or an
interrupted connection, see [troubleshooting](troubleshooting.md).

## Optional reboot review

Only an interactive Labctl update can offer a reboot. The default is no.

### Proxmox

After a successful host update with a pending flag and unchanged boot ID,
Labctl checks the standalone node for active tasks (except the node console) and locked guests. It
lists running guests with Start at Boot off before asking
`Reboot Proxmox now? [y/N]`. All running guests will be interrupted.
After approval it repeats the checks under the maintenance lock. Changes
to guest state or running configurations, unavailable evidence, incomplete
logs or a failed intent write prevent dispatch. External administrators
can still start work outside this lock. Avoid concurrent maintenance.

Labctl records intent, requests a normal systemd reboot once and records
`requested` if possible. Neither state proves recovery. After startup,
`labctl history host` shows the [observed transition](#host-reboot-history)
and guest counts when the boot IDs match. JSON preserves reboot_action and
adds reboot_recovery from `host/recovery.json` in the private run directory.
Use `labctl history --boots` for the underlying guest report. The reboot
flag and priority recorded at update end remain historical observations.

### Guests

Guest review requires a successful update, valid boot ID and reviewed
recovery profile. Either an OS reboot flag or a verified newer VM kernel
with an absent flag qualifies, including pre-existing requests. An unreadable
flag prevents a kernel-only request. The runner rechecks both signals and
defers if the evidence changes before dispatch. A failed
guest, stopped guest or missing recovery profile is never an implicit target.
Interrupted updates and unknown update outcomes skip the review.

- Enter leaves everything running. With several candidates, a approves all
  listed candidates immediately and s opens a checklist. Move with arrows,
  toggle with Space, press Enter to review, then confirm [y/N]. Esc cancels.
  A single candidate uses [y/N].
- If Proxmox has /run/reboot-required, the default is [D]efer. This schedules
  nothing. A manual host reboot also restarts guests configured for Start at
  Boot. Check any exceptions and verify service recovery yourself after a
  host restart. This command never restarts Proxmox.
- Confirm an appropriate outage window. Probes check for interactive terminals
  and package activity but cannot detect every user, player or ongoing job.
  Ctrl+C cancels further requests. Already dispatched guests remain under
  observation. In managed tmux, detach instead to let the workflow finish.

The runner releases the host maintenance lock for review. Under a new lock it
rechecks identity, configuration digest, pending changes, active Proxmox tasks,
service readiness, boot ID and reboot request before a durable intent record.
LXC uses the guest's own systemd reboot request. This avoids forcing a slow container to stop on timeout. VMs use qm reboot with a
180-second graceful shutdown timeout. No force, retry, standalone start,
or automatic resume. If the reply is lost, only observe.

After a request, poll for up to five minutes plus in-flight probe time.
Recovery needs a changed boot ID, responsive management, configured checks
and a cleared reboot flag on that new boot. When a newer VM kernel was
identified, recovery also requires that exact release to be running.
A different release yields `kernel_mismatch` and requires manual review.
Labctl never retries the reboot. An uncertain outcome, service
failure or remaining flag is reported separately and produces a nonzero
result. Inspect guest state before intervening. The original update verdict
remains available in history alongside reboot_action. An intent with no
final result is unverified. Inspect events.jsonl for timing and evidence.

## Guest checks after Proxmox starts

When enabled, the systemd timer fires once per host boot, no sooner than 30 seconds
after boot. The oneshot service starts after pve-guests.service. It runs
directly from /opt/labctl/current, independently of tmux and interactive
updates. Check timer enablement with `systemctl is-enabled homelab-postboot.timer`. No daemon stays running.

The check covers enabled inventory guests configured for Start at Boot.
An expected guest which is stopped counts as missing. Nothing starts,
reboots, repairs or updates guests. A VM migration, identity mismatch or
unavailable configuration can prevent verification.

Up to four probes run at once. The [shared retry policy](#automatic-health-retries)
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

### Host reboot history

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

### Operations

- `labctl history --boots` shows the most recent 20 boot
  reports. Add --json for per-guest attempt counts and observed milestones.
  Reports live under /var/log/homelab-updater/boots, one per host boot ID.
- `/opt/labctl/current/bin/postboot --check` runs one check per guest without saving
  a report or sending notifications. A nonzero exit indicates a problem.
- `journalctl -u homelab-postboot.service -b` shows the current boot summary.
  Unresolved failures generate one message to local root via the configured
  Proxmox forwarding route. A clean run sends nothing.
  Startup uses the [shared recovery email](#guest-recovery-email)
  with the expected guest count, observed startup progress and a reminder
  to review `labctl history --boots`. A report error can trigger a message
  even when no guest failures are known.
- `systemctl disable --now homelab-postboot.timer` disables future runs.
  Unit sources live in systemd/. Installed copies live in /etc/systemd/system.
  After changing a unit, reinstall the copy and run systemctl daemon-reload.
  Starting the timer manually after its deadline can immediately run the check.

## Automatic health retries

Host startup, guest reboot recovery and post-update health use the timing
policy in `updater/backoff.py`. The first check starts immediately once
monitoring begins. After an unsuccessful attempt, wait 5, 10, 20, then
30 seconds between attempts. The delay stays at 30 seconds. Probe time
counts toward the five-minute window. Only observations repeat. Labctl
never repeats an update, reboot request or repair.

- [Host startup](#guest-checks-after-proxmox-starts) schedules guests independently within a shared
  deadline and stops outstanding probe workers at the deadline.
- Each dispatched guest reboot has its own window. A verified boot ID
  remains evidence if a later service check times out. Existing terminal
  results such as a confirmed wrong kernel or a remaining reboot flag
  still end recovery immediately.
- Post-update health shares one deadline across the batch. Each round
  waits for its checks to finish and retries only unresolved targets.
  Successful and reachable-only targets leave the queue. Unsafe scripts
  and identity mismatches stop further probes of that target.
- Guest recovery and post-update probes already in flight can finish
  after the deadline. Only final unresolved issues trigger notifications.
  Manual `labctl health`, direct health scripts and `postboot --check`
  run once per target and never send mail.

## Post-update health

Host-only, single guest and batch updates check service health
after reboot decisions. The HEALTH dashboard runs up to four checks at
once under the maintenance lock. It reuses the health scripts and skips
updater preflight. Guest identity and running state are checked against
one fresh Proxmox inventory snapshot per round before connecting.

- Include dispatched updates with a confirmed exit, even if the update
  failed. Exclude parked targets, skipped jobs and preflight failures.
- Check guests whose reboot was declined or deferred. Dispatched guest
  reboots already have a recovery verdict and alert path. Reuse those
  results, including unresolved outcomes, without another probe or email.
- A requested or uncertain host reboot ends this workflow. After a host
  restart the startup service checks guests expected to start at boot.
  Interrupted batches and unknown update completion also stop scheduling.
- A guest without a configured health script can be reachable only.
  Missing expected scripts, failed checks and unknown outcomes require
  attention if unresolved after [automatic retries](#automatic-health-retries).

The terminal shows totals and exceptions. `labctl history` keeps the
original update exit and a separate health status. History JSON includes
`post_health` with the round count, timestamp, detail and final service receipt when available.
A failed or unverifiable check adds a warning, returns nonzero and triggers
one consolidated post-update email using the shared layout. Reboot failures
are reported separately. Manual health commands never send these emails.

## Guest recovery email

After all dispatched reboots finish observation, Labctl submits one email
per batch to local root through the Proxmox mail route if any guest still
needs attention. The subject includes the affected count, for example
**[Labctl] 2 guests need attention**. The total counts only dispatched
requests. Both recovery workflows share a mobile HTML layout and a plain
text alternative. Each affected guest gets a separate section with its
name, ID, outcome and available failed checks from the latest receipt. Check `labctl history` and the guest's event log for full details.

An unverified boot, incomplete recovery, unexpected kernel or remaining
reboot flag triggers the summary. Guests that recover on retry, fail
preflight or never receive a reboot request are omitted. Cancelling the
queue still allows reporting on dispatched guests. A mail submission error
prints a warning and preserves the recovery result.

Manual `labctl health`, direct guest health scripts and `postboot --check`
stay silent by email. The [automatic startup service](#guest-checks-after-proxmox-starts) reports
host restart recovery separately.
