# Check service health

Check whether guests respond and their services are ready. Manual checks
run once and send no mail. Use [preflight](#preflights) for update readiness.

| Task | Command on the Proxmox host |
| --- | --- |
| Check the host and guests | `labctl health` |
| [Inspect individual services](#reading-results) | `labctl health web -v` |
| Read a [service receipt](#service-receipts) | `labctl health web --json` |
| Inspect [scheduled checks](#scheduled-checks) | `labctl monitor status` |

To test more than connectivity, [install a guest health script](#guest-health).
For automatic checks, see [reboot recovery](recovery.md) and
[post-update health](#post-update-health).

## Scheduled checks

Monitoring is off by default. Review the guest checks first. Run these
commands as root on the Proxmox host.

| Task | Command |
| --- | --- |
| Send one test email without changing monitoring | `labctl monitor test` |
| Start scheduled checks | `labctl monitor enable` |
| Check for missed rounds and unresolved incidents | `labctl monitor status` |
| Stop scheduled checks and keep incident history | `labctl monitor disable` |

Enabling monitoring validates [concurrency settings](configuration.md#concurrency)
before changing the timer. If a later edit breaks those settings,
`labctl monitor status` shows the error and `labctl monitor disable` still
works. Fix the file and check it with `labctl list`.

A change sends one confirmation to `root`. Repeating the same command
sends nothing. If submission fails, the timer change still succeeds and
you get a warning on stderr. The test command returns an error on submission
failure. Check your inbox to verify delivery.

The first round starts about ten minutes after enabling the timer or
booting. The next round starts five minutes after the previous one ends.
By default, each round checks up to four targets at a time including the host, using the
existing health probes without update preflights or immediate retries.
The service has a ten-minute timeout. A busy maintenance lock, unfinished
maintenance session or startup check skips the round. If a check is
already running, wait for it to finish before starting maintenance.

- Two failing observations of the same check trigger one alert. Further
  failures stay silent. One explicit pass sends a recovery with the
  approximate time since the first failure and resets the alert.
- Labctl groups changes into one email per round. It retries a failed mail
  submission when the next observation confirms the same condition.
  Delivery can repeat if the process exits after submission but before
  recording it. Keep secrets out of check names and reasons.
- Each guest name and ID has independent checks. A script with no receipt
  counts as one check. A probe failure, such as a connection error, is
  tracked separately. A successful connection cannot clear a failed service.
- Stopped, disabled, locked or mismatched guests are skipped. This also
  means unexpected power-offs do not trigger alerts. Missing or renamed
  checks leave previous incidents open. A skipped round cannot confirm
  either an outage or a recovery. Manual and maintenance checks have
  independent results and never change scheduled alert state.

### Check the monitor

Run `labctl monitor status` to see the last complete round, next scheduled
check and open incidents. An active timer alone does not confirm that the
service ran successfully. If you see a warning, inspect
`journalctl -u labctl-monitor.service`.

| Warning | What to check |
| --- | --- |
| Timer or service failed | Look for a systemd timeout, configuration error or failed mail submission. |
| No complete check for 20 minutes | Check for ongoing maintenance or repeated skips. The timer must have been active for at least 20 minutes before this warning appears. |
| Timer start time unavailable | Compare **Last check** with the service journal. Labctl cannot tell how long the timer has been active. |
| Incomplete round | Check for slow targets or a low [health concurrency limit](configuration.md#concurrency). |

After eight minutes Labctl stops starting probes so running probes can
finish and results can be saved before the ten-minute timeout. Completed
observations still count. Deferred targets keep their previous incident
state and the next round starts with the first deferred target if still
eligible. **Last check** stays at the last complete round.

These warnings appear on request. They do not send email. An unavailable
schedule is never estimated. Use `labctl monitor disable` before planned
work outside Labctl. This stops the timer and keeps outage state for the
next enable. See [installation and removal](install.md#scheduled-monitoring)
for file locations and rollback behavior.

## Preflights

Use `labctl health` to check services and `labctl preflight` to check
maintenance readiness. Run either without targets for the host and all
eligible guests.

```sh
labctl preflight web
labctl preflight host
labctl preflight --group vm --json
```

- **Host** checks that the command runs as root on the local Proxmox
  node and runs `dpkg --audit`.
- **Basic guest check** verifies updater access, permissions, configured
  digests and VM account and sudo policy. Without a guest preflight script,
  a successful check reports `basic`.
- **Guest preflight** also runs the optional
  [standalone script](configuration.md#standalone-preflight). Success reports
  `pass` (`passed` in JSON). A failed, unsafe or timed-out script blocks that guest. A missing
  script also blocks it when pinned.

Preflight does not request an APT refresh, apply changes or grant approval.
`labctl update` always checks again before dispatch. There is no requirement
to run a separate preflight first.

**Migrating automation from v1.1 and earlier.** Use `labctl preflight --json`
for updater readiness (mode `preflight`). Run `labctl health --json` as well
if both results matter. The health runner no longer invokes updater
preflight. A guest's own health script may still call its own checks.

## Reading results

Both commands check eligible targets once. A `basic` result or a skipped
target does not by itself cause a nonzero exit. Inspect individual results
when a full check is required.
By default, up to four targets run concurrently. See [concurrency](configuration.md#concurrency). The dashboard count advances once
per completed target, including failures. Skipped targets stay in the final
table but do not count toward progress. Results retain inventory order.
JSON and redirected output omit progress.
The DETAIL column appears only when a row has context to show, such as
a failed check or missing health script. Passed, stopped and disabled rows
show only their state. Health rows and totals use pass and fail. On color terminals,
targets are bold, pass is bold green and fail is bold red. LXC uses cyan,
SSH magenta and QGA bright blue. Local and other states stay plain.
JSON keeps the original passed and failed values and full details. For `health`, add `-v`
or `--verbose` to see each reported check and the count passed. For example,
`labctl health app -v` shows the configured checks.
The formatting uses the same receipt without repeating any probes.
Guests with no receipt have no per-service breakdown. For automation,
use `--json` alone. The health JSON mode remains `check`.
Host inspection validates the local /usr/local/bin/health JSON receipt.
Include a package audit and relevant management services in the host check.
Checking unit state alone does not verify network reachability.
Missing, unsafe, malformed and failed receipts cannot pass. The host upgrade
preflight remains a separate package audit, so service checks do not block
repairs. No package refresh or upgrade is requested during inspection. Each
guest must pass the planner's identity and availability checks before contact.

- For `health`, **basic** confirms connectivity only. No optional health
  script was found. **passed** means the host receipt or
  [guest health script](#guest-health) passed.
  Use `labctl health guests --json` for individual check results and optional
  reasons in [health receipts](health.md#service-receipts).
  A guest may check service readiness, storage mounts or application access.
  These checks can read services, write normal logs or take temporary locks.
- **disabled** and **stopped** skip without contacting the guest. **unknown**,
  **mismatch**, **blocked** and **failed** mean the check was not established
  or failed. They return status 1. Input errors return 2. No automatic retry
  or repair is attempted. JSON adds a detail field per row. Raw guest output
  is intentionally omitted.

## Guest health

Install a read-only executable at `/usr/local/libexec/labctl/health` inside
the guest. Labctl discovers it automatically. For example, this check
requires both nginx and a local endpoint to respond.

```sh
#!/bin/sh
set -eu
/usr/bin/systemctl is-active --quiet nginx
/usr/bin/curl -fsS --max-time 5 -o /dev/null http://127.0.0.1/health
```

Exit zero when ready and nonzero otherwise. To identify which service
failed, [return a JSON receipt](#service-receipts).

If the script is absent, Labctl checks connectivity alone unless the
script was reviewed or mirrored. A missing reviewed or mirrored script
fails even on scheduled checks. Labctl verifies any [recorded digest](configuration.md#review-guest-files)
on the open file. Strict mode rejects unreviewed health scripts. A broken
link, unsafe mode or timeout fails the check.

Use root ownership and mode 0755. The file must be regular, at most 1 MiB,
with one hard link, no symlink, set-ID or group/world write bits.
Follow the [parent directory checks](configuration.md#check-existing-guest-permissions). The runner opens the file
once, validates it and executes that same file in the guest. There is no
shell interpolation or execution of the host mirror. Use a shebang, absolute
paths and no arguments. The working directory is /. Avoid relying on the
script filename. Execution is as root inside LXC or as the configured account
on SSH and guest-agent VMs. No new sudo permissions are granted.

No restarts or repairs. Keep checks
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

The standalone update command on a guest is unchanged. Reboot eligibility
still requires explicit reboot = "serial" or "parallel" in the inventory
and successful service checks. A new script cannot authorize a reboot.

## Post-update health

Host-only, single guest and batch updates check service health
after reboot decisions. By default, the HEALTH dashboard runs up to four checks at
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

## Automatic health retries

Host startup, guest reboot recovery and post-update health use the timing
policy in `updater/backoff.py`. The first check starts immediately once
monitoring begins. After an unsuccessful attempt, wait 5, 10, 20, then
30 seconds between attempts. The delay stays at 30 seconds. Probe time
counts toward the five-minute window. Only observations repeat. Labctl
never repeats an update, reboot request or repair.

- [Host startup](recovery.md#guest-checks-after-proxmox-starts) schedules guests independently within a shared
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

## Version control and rollback

For the full mirror and flat file migration, see [Capture guest files](capture.md).
To pull just the health script directly, use the following
commands, replacing web with the inventory name or using guests for
the entire running fleet.

```sh
cd /opt/labctl/current
./bin/sync-health web
git -C /etc/labctl/guests status --short
git -C /etc/labctl/guests diff -- web/usr/local/libexec/labctl/health
```

The helper keeps using `web/health` if that flat copy still exists.
An `excluded` result means [site capture rules](capture.md#site-capture-rules)
skipped that script. Its existing mirror and health checks are unaffected.

[Review the captured files](capture.md#verify-or-undo) before committing.
Inspect new files separately because `git diff` omits untracked files.

Before changing a deployed check, preserve its original content, ownership
and permissions. Verify the installed digest before rollback to avoid
overwriting subsequent edits. Restore on the guest, check service readiness
and capture the restored version separately.
