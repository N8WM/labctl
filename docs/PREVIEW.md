# Maintenance preview and preflights

Use labctl on Proxmox. Substitute names from your inventory for the examples.
List and plain plan never run guest commands.
Adding --packages contacts eligible targets for read-only simulations. The examples below do not upgrade anything.
The explicit `update` subcommand described separately below performs real maintenance.

```bash
labctl list
labctl plan
labctl plan host
labctl plan guests
labctl plan builder web
labctl plan --json
labctl health
labctl health builder --json
```

With no arguments Labctl prints usage and exits successfully.
Use `labctl plan --help` for details. The action comes first.
Guest names are always targets, even when a guest shares a command name.
The former mode flags and implicit plan syntax are rejected. Use `plan`
for a full preview. Read-only views deduplicate names in inventory order.
Use distinct names for selected guests. Use host or guests alone for that
scope. With no target, labctl update selects [combined maintenance](#combined-maintenance).

Use --group with lxc or vm to filter
list, plan (including --packages), health or pending. These groups
follow inventory transport automatically. They exclude the
host and preserve ordering and normal eligibility checks. An empty group
stays empty. Group selection cannot launch maintenance, attach to a session,
or be combined with named targets or offline history.

```bash
labctl plan --group lxc
labctl list --group vm
```

## Cached package simulation

On Proxmox, use `labctl plan --packages`
for the fleet or append names such as `gateway app`. Add --json for
structured results. Plain plan stays fast and local to Proxmox.

This opt-in preview contacts at most two eligible targets concurrently. It
runs apt-get --simulate against existing indexes, without refreshing lists,
downloading archives, running guest wrappers or requesting sudo. The host
uses dist-upgrade with removals forbidden. Guests use upgrade with new
packages allowed. No autoremove, Docker, application or reboot simulation
is included. Application actions remain visible even with zero APT changes.

The estimate pairs APT's Inst and Conf simulation records, checks exact
versions against local python3-apt metadata and sums package archive sizes.
It shows up to 24 new names per target. Cached archives can reduce network
traffic. Stale indexes, concurrent package changes and differences in APT
configuration or permissions can affect the result. APT simulation does
not lock the package database. The estimate never authorizes a transaction.

Missing indexes or python3-apt, unsupported output, warnings, conflicts,
timeouts and transport failures can make estimates unavailable. Review
the coverage count. Unavailable targets are excluded from totals and cause
exit 1. JSON keeps eligibility separate from apt.error and reports the
cached source and apt_totals. These estimates never suppress a future refresh.

## What a plan means

- list reads /etc/labctl/inventory.toml offline. Python 3.11+ and its standard
  library are sufficient. Inventory order defines intended execution order.
- plan uses one read-only Proxmox cluster resource request when needed.
  Planned guests are running on this node with matching name, ID and type.
  This does not establish SSH reachability, guest-agent availability, the
  identity behind an IP address, package state or application readiness.
  Each eligible target shows expected work from reviewed local metadata.
  JSON exposes ordered actions and possible impact. Empty actions on a
  planned guest mean scope unreported. Skipped targets have no planned work.
  Plain plan does not refresh package indexes, inspect live wrappers or predict
  application versions. A single-guest run repeats the same advisory scope
  before confirmation. Execution always uses the installed wrapper.
  Host selection is informational. Impact notes highlight selected services
  that may interrupt access. Other services may also restart.
- Disabled entries are excluded even if powered on. Stopped guests are skipped.
  Unavailable, conflicting, locked or template targets are flagged. The
  preview exits 1 for unresolved or blocked states and 2 for invalid input or inventory.
  A normal preview exits 0, including intentional skips.
- Stopped guests skip regardless of Start at Boot.
  A manual start makes a guest eligible at the next plan. To exclude even a
  running guest, set enabled = false.

## Development

The entry point is bin/labctl. updater/inventory.py validates the guest configuration,
updater/planner.py selects targets and evaluates status, and updater/cli.py
handles arguments and rendering. JSON list, plan and check outputs use schema version 1.
Run ./tests/run after changes. Installed and development builds read /etc/labctl/inventory.toml.
Guest mirrors live under /etc/labctl/guests/.

## Host maintenance

Use `labctl plan host --packages` for a read-only simulation from
cached lists or `labctl health host -v` for the package audit and service checks.

The coordinator runs `updater/host.sh` directly for host maintenance.

**Real maintenance** starts with `labctl update host`
as root on Proxmox. Use `labctl status` to see whether an existing
managed session will be rejoined. Rejoining never changes its target.

1. The host coordinator verifies the local node, acquires the shared lock,
   checks dpkg and refreshes APT indexes once. The lock covers the prompt.
   A failed refresh or unverified simulation stops the run.
2. Review the upgrade count, additions, download estimate and separate
   automatic cleanup policy. Enter defaults to cancellation at [y/N].
   Cancellation leaves refreshed lists in place. No packages are installed
   and no confirmed run is recorded.
3. After approval, the coordinator records pending state and rechecks the
   audit, identity and simulation. Changed package names, candidate versions
   or estimates require a new preview. The updater lock does not exclude
   independent package managers. Avoid concurrent manual package work.
4. The local script simulates and applies dist-upgrade with --no-remove.
   After a clean audit and dependency check, autoremove can remove unused
   packages. Those removals are outside the upgrade estimate. Both integrity
   checks run again. A failure stops subsequent steps. There is no rollback
   or automatic retry. Management services may restart.
5. Use `labctl history host --json` for confirmed outcomes and
   observations, and `labctl pending host` to recheck current state.
   Host results use job_id host, transport local and a null VMID. Logs
   follow the same retention policy as guests. Detach with Ctrl-b then d
   and resume using `labctl attach`. An interruption requests a stop
   before dispatch. Once running, the local package manager has no fixed
   kill deadline. Inspect incomplete results before attempting another run.

Host runs never dispatch guest updates. A successful interactive run with a
verified reboot request can offer a separate restart. See [reboot review](#optional-reboot-review).

## Live dashboard

Interactive preparation, updates and health checks share one temporary
terminal view. The header shows the phase, resolved targets out of the
planned total and elapsed time. Stopped and disabled guests stay outside
the count. During preparation, UPGRADES counts APT upgrades. The approval
screen also shows additions, estimated download sizes and possible outages.

| Phase | What each row means |
| --- | --- |
| PREPARING | Queued, checking, then ready or unavailable. A required preview failure blocks approval. |
| UPDATE | Preflight, updating, then verifying while Labctl collects final observations. Complete means the job succeeded. |
| HEALTH | Checking, then the health result. The final table includes any useful failure details. |

While a row says `updating`, its spinner advances only when Labctl receives
output from that target. Multiple chunks between draws advance it one step,
up to eight frames per second. Silence freezes the spinner while elapsed
time continues. A quiet or buffered command may still be working. Labctl
uses structured state transitions for progress and never treats silence as
a failure.

Preparation, preflight, verification and health checks use timed spinners
at four frames per second. Short windows prioritize active work and keep
visible rows in inventory order. Widen the window to restore optional columns.

The temporary view closes before approval, reboot decisions or final reports.
Long batch details open in less with colors preserved. Use Space to page,
the arrow keys to scroll, / to search and q to return to the preview.
Short details and terminals without a pager use inline text.
Plain terminals get line output. Redirected health reports and JSON have
no live display. NO_COLOR suppresses color and emphasis.

Raw updater output goes directly to the private output.log in each target's
run directory. Failures show the log path. See [run history](#run-history).
Verifying collects maintenance evidence. Run `labctl health` for an
independent service check. The dashboard does not schedule extra probes.

## Preflights

Run `labctl health` for the host and all eligible guests.
Up to four targets run concurrently. The dashboard count advances once
per completed target, including failures. Skipped targets stay in the final
table but do not count toward progress. Results retain inventory order.
JSON and redirected output omit progress.
The DETAIL column appears only when a row has context to show, such as
a failed check or missing health script. Passed, stopped and disabled rows
show only their state. Health rows and totals use pass and fail. On color terminals,
targets are bold, pass is bold green and fail is bold red. LXC uses cyan,
SSH magenta and QGA bright blue. Local and other states stay plain.
JSON keeps the original passed and failed values and full details. Add `-v`
or `--verbose` to see each reported check and the count passed. For example,
`labctl health app -v` shows the configured checks.
The formatting uses the same receipt without repeating any probes.
Guests with no receipt have no per-service breakdown. For automation,
use `--json` alone. The existing JSON mode value remains `check`.
Host inspection validates the local /usr/local/bin/health JSON receipt.
Include a package audit and relevant management services in the host check.
Checking unit state alone does not verify network reachability.
Missing, unsafe, malformed and failed receipts cannot pass. The host upgrade
preflight remains a separate package audit, so service checks do not block
repairs. No package refresh or upgrade is requested during inspection. Each
guest must pass the planner's identity and availability checks before contact.

- **basic** confirms guest access and an executable /usr/local/bin/update.
  Non-root VM accounts also need a successful noninteractive sudo permission
  lookup. Basic means no optional health script was found.
- **passed** indicates a passing host receipt or successful reviewed guest check.
  The health command also runs the [guest health script](BOOT.md#guest-health).
  Use `labctl health guests --json` for individual check results and optional
  reasons in [health receipts](BOOT.md#service-receipts).
  A guest may check service readiness, storage mounts or application access.
  These checks can read services, write normal logs or take temporary locks.
- **disabled** and **stopped** skip without contacting the guest. **unknown**,
  **mismatch**, **blocked** and **failed** mean the check was not established
  or failed. They return status 1. Input errors return 2. No automatic retry
  or repair is attempted. JSON adds a detail field per row. Raw guest output
  is intentionally omitted.

### Minimal enrollment

Append one block to /etc/labctl/inventory.toml using a unique Proxmox name and ID.

```toml
[[guest]]
name = "new-service"
id = 900
transport = "lxc"
```

For qga add user. For ssh add user and address (IPv4) and verify the host key
before use. Set enabled = false to park a target. Use list then plan and
health with the name. No other registration is required for the preview.
For maintenance, install and review the guest updater before enabling it.

Optionally add `actions = ["APT upgrade and cleanup", "Refresh application"]`
and `impact = "Dashboard"` to the guest entry before any check_files table.
These are descriptive labels only. Review them when changing the wrapper.
Omit unknown actions. A newly enrolled guest still works without these labels.
Never include shell commands, credentials or private configuration.

Optional deeper checks require reviewing the installed wrapper's check-only
path, including any helper it calls. Add [guest.check_files] immediately under
the entry with update set to its lowercase SHA-256 and any additional reviewed
helper basenames mapped to their digests under /usr/local/bin.
Before invoking --check-only, the probe compares those
digests on the guest. A change requires review before refreshing the digest.
Remove the optional table to return to basic checks. Do not edit a wrapper
while checking it. The digest guard assumes a trusted guest.


## Package preview before confirmation

The single-guest confirmation screen identifies the guest, CT or VM number and Proxmox
node. It lists planned actions and any known interruption, then shows APT
upgrade counts, new packages and archive size. Provisional counts carry an
estimate note. Index handling is automatic and recorded in history. Narrow terminals
show stacked values. Review the target, especially after reattaching.
Enter accepts the capitalized choice. All individual guest updates use
[Y/n]. Interruption notes remain visible and do not change the default.

A batch shows common work once, then each target, ID, APT counts, archive MB and possible
interruptions. A tilde indicates an estimate, + marks new packages and ? means
unavailable. Application work can still run when APT shows zero. At the prompt,
enter d for actions and package details without repeating preparation or
authorizing anything. The batch runner asks once
with [y/N] before any upgrade. Yes covers all eligible guests in order.
Enter declines the entire batch. There are no per-guest prompts, even when
only one guest remains eligible. Empty batches do not prompt.

Answer y, yes, n or no in either case. Invalid input repeats the question
without repeating preparation. Ctrl+C and end of input cancel before dispatch.
See [optional reboot review](#optional-reboot-review) for the separate post-update decision.

Interactive previews use the terminal palette. Bold highlights the target and
figures, cyan identifies labels and yellow marks potential interruptions or
missing evidence. Color carries no unique information. Set NO_COLOR=1 before
starting a session for plain text. Redirected output and dumb terminals use
plain text. Reattaching displays the existing session's formatting.
The default for existing wrappers is a cached estimate. An unavailable estimate
is explicitly marked and the ordinary guest refresh still runs after confirmation.
No package count can suppress backups, Docker pulls or service checks.

Guests explicitly enrolled for [fresh preparation](PREPARATION.md) instead
refresh indexes and simulate before the prompt. Cancellation leaves the refreshed
indexes in place. A failed preparation blocks dispatch. A stale confirmation
requires a new run. Never send preparation flags to an unreviewed wrapper.
The confirmation event stores the estimate and its source, excluding the receipt.

## Combined maintenance

**`labctl update` can upgrade Proxmox and every eligible inventory guest.**
Bare `labctl` shows help. Use `labctl plan` for a read-only scope preview.
An open managed session takes precedence. Rejoining never expands it.

1. Check eligibility before refresh. Skip stopped and disabled guests.
   Resolve blocked, mismatched or unavailable targets before proceeding.
   If all guests are parked the approval covers only the host.
2. Under the maintenance lock, audit the host, refresh its indexes and
   simulate its guarded upgrade. Prepare up to two guests at once. Failed
   required previews cancel the batch. The lock is released for review.
3. Check the host and guest impacts and APT estimates. Application work may
   still run with zero packages. Enter d for details from the same preview.
   One [y/N] covers all displayed work. Enter declines.
4. Reacquire the shared lock. Revalidate the host package plan, run the
   existing host job, then run guests sequentially in inventory order.
   Each target retains its own log and outcome under the same batch_id.
   Use `labctl history --json` to correlate them.

| Event | Scheduling decision |
| --- | --- |
| Host failure or changed package plan | Leave all guests unstarted |
| Confirmed guest failure | Continue with independent remaining jobs and return nonzero |
| Unknown completion, batch log or history failure, or Ctrl+C | Let active work finish where observable and launch no more jobs or reboots |
| Client detaches or VPN drops | The managed tmux worker continues |

Stopping scheduling never sends a cancellation to an active updater.
Attached host, LXC and SSH upgrades have no wall-clock kill timer.
SSH connection loss can still leave remote completion unknown. QGA
observation can expire without killing the detached job. Check actual
state and history before retrying. No automatic retries or rollback.

After a clean run with a host reboot flag, Labctl offers the host reboot
first. Accepting it skips individual guest restarts. Declining it or having
no pending host reboot allows the usual guest review. If the host reboot
check is blocked or dispatch is uncertain, no further reboot is attempted.
A confirmed guest failure defers the host reboot to avoid restarting that
guest. Only eligible successful guests enter guest review. For host startup
results see `labctl history --boots`.

## Guest batches

Start with `labctl plan guests` on Proxmox. To narrow the preview,
replace guests with exact service names separated by spaces. For example,
`labctl plan storage worker` previews two containers.

**Real maintenance** uses `labctl update storage worker` for that
pair or `labctl update guests` for all eligible guests. Enrolled
guests can refresh indexes before approval. Up to two guests prepare at once.
Stopped and disabled guests stay excluded even if they start later. Resolve
blocked or unknown targets before trying again.

One [y/N] covers the displayed selection. After approval the runner takes the
maintenance lock and updates one guest at a time in inventory order. Each guest
gets a fresh identity and eligibility check before dispatch. A changed target
cannot be silently substituted. A confirmed failure allows later jobs to run
and makes the batch exit nonzero. An uncertain outcome stops further launches.
Ctrl+C during an upgrade lets that job finish and leaves the rest unstarted.
No automatic retry, resume or reboot. Inspect history before starting a new run.

The [session controls below](#single-guest-maintenance) apply to both modes.
Rejoining never appends targets to an existing session. Each approved guest
gets a private run directory with a shared batch_id in its metadata. Use
`labctl history --json` to correlate results after disconnects.
The final dashboard lists target outcomes and elapsed times, then counts successes among approved targets. Actionable alerts follow, including those from successful guests.
Severity does not affect order or approval.

## Single-guest maintenance

On Proxmox, preview `labctl plan web` and review the guest
script and maintenance window. To actually upgrade that guest, use
`labctl update web` from an interactive terminal and confirm the displayed guest. Guest runs have no unattended confirmation or JSON mode.
From a normal SSH terminal, labctl update starts or rejoins one dedicated Labctl
tmux session. Repeating labctl update with another valid guest rejoins the open run.
It cannot queue another guest. Verify the displayed target before confirming.
Inside your own tmux the run runs directly there if no managed session exists.
Use your own tmux controls in that case.

- Detach with Ctrl-b then d. The worker stays on Proxmox. An early detach
  normally returns 75. Check the outcome before considering another run.
- Use `labctl status` (optionally --json) to check the managed
  session or `labctl attach` outside tmux to reconnect.
  Neither command can launch an update. Status only describes the managed
  session. An absent session says nothing about guest completion.
- A finished session retains the exit code and waits for Enter to
  close. Closing normally returns the exit code to attached terminals.
  If the session or SSH connection dies unexpectedly, consult history.
  Never infer success from a disconnected client or retry automatically.

The runner locks the host maintenance lock, rechecks identity, runs the
appropriate preflight, revalidates eligibility and records output from the installed
guest updater. It does not perform its own backup of application data.
Ctrl-C before dispatch cancels. During an upgrade the runner defers ordinary
interrupts to let the job finish. A hard disconnect may still leave remote
work running. Check the log and actual state before retrying.

Each confirmed attempt writes a separate private UTC-stamped log in
/var/log/homelab-updater/. See [history retention](#history-retention). Treat guest
output as sensitive. A zero exit confirms wrapper success only. Check the OS
support lifecycle and application behavior separately.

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
`labctl history host` shows the [observed transition](BOOT.md#host-reboot-history)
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

### Automatic health retries

Host startup, guest reboot recovery and post-update health use the timing
policy in `updater/backoff.py`. The first check starts immediately once
monitoring begins. After an unsuccessful attempt, wait 5, 10, 20, then
30 seconds between attempts. The delay stays at 30 seconds. Probe time
counts toward the five-minute window. Only observations repeat. Labctl
never repeats an update, reboot request or repair.

- [Host startup](BOOT.md) schedules guests independently within a shared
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

### Post-update health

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

### Guest recovery email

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
stay silent by email. The [automatic startup service](BOOT.md) reports
host restart recovery separately.

### Configuring recovery

Guest [health scripts](BOOT.md#guest-health) are automatically discovered
at /usr/local/bin/health. Missing or failed checks prevent a reboot.
Review storage and writer dependencies before enrolling any guest.

Guests with reboot = "parallel" can run together, at most two.
Use reboot = "serial" to run alone. Omit reboot to exclude the guest. For a real ordering constraint, add one optional
line to the guest entry in /etc/labctl/inventory.toml before any check_files table.

```toml
reboot_after = ["storage"]
```

This dependency example applies only when both guests are selected. It never
adds a guest, changes update order or changes Proxmox startup settings.
A failed prerequisite defers its selected dependents. Unrelated guests
continue after their own checks. Unknown inventory names and cycles are
rejected. Loss of shared Proxmox inventory, history write failures and
cancellation prevent new groups from starting.

## Run history

Run `labctl history` or `labctl history --json`.
Both read local metadata only. Pass one or more exact guest names to filter
offline, including guests that are no longer in inventory. Use --priority
with urgent, warning, info or unclassified to match the highest recorded
observation priority. A failed update can have informational findings.
The status and priority columns answer different questions.

```bash
labctl history storage
labctl history --priority warning
labctl history --json --priority urgent proxy gateway
```

History aligns numeric columns on the right and text on the left. Narrow
terminals show stacked fields. Older standalone logs remain available on disk.
Installed releases and development share history.

Each run has a directory ending in `.run` under `/var/log/homelab-updater`.
For a guest named `web`, output goes to `web/output.log`. Schema 1 stores manifest.json (target, transport, guest
configuration fingerprint and Git HEAD when available), events.jsonl (stages),
`web/result.json` and summary.json. Times are UTC and durations are monotonic.
The output filename is relative to the log directory. HEAD does not identify
uncommitted edits. Treat the raw output as sensitive, untrusted data.

History shows job duration (including preflight) and the last recorded
runner stage when available. A dispatch means the runner reached the handoff.
It does not confirm each individual action ran. JSON includes the expected
actions and possible interruption captured at confirmation. These fields
remain absent for older records. Reading history never contacts guests.

An active run or a missing or damaged summary can appear as unverified.
Unknown means the runner could not confirm the outcome. Check the live guest
and output before considering another attempt. Never retry automatically.
Busy means the maintenance lock prevented dispatch. History write failures
raise a warning and never trigger another launch.

## History retention

History retention runs locally without extra commands, settings or prompts.
Routine cleanup is silent. Viewing history never triggers deletion.
Cleanup never contacts guests or invokes package tools.

- After a confirmed success or failure, Labctl closes
  output, publishes the final summary and attempts cleanup. A busy lock
  defers cleanup. Failures produce a warning without changing the exit code.
- Protect the ten most recent confirmed sessions globally. A batch counts
  once across its guest records. Also protect each
  (service name, VMID) pair's latest confirmed attempt and latest confirmed
  updater dispatch. A failed preflight cannot replace the last actual
  update. These protections persist even when a guest is offline or removed
  from inventory. Older history for an offline guest still ages normally.
- Remove eligible records at 30 days from UTC completion, then oldest first
  until combined managed file sizes are at most 250 MB (decimal). Protection
  takes precedence. A warning indicates the limit could not be met.
- The budget counts logical bytes of verified completed single-v1 runs.
  It excludes unmanaged data and filesystem overhead. Active, unknown,
  damaged, extra-file and linked records are skipped. Standalone logs,
  older layouts, production logs, backups and Git repositories are outside
  retention. Skipped records may require manual review.
- Cleanup rechecks each directory before removing its known files. A
  partial deletion is left for manual inspection. The most recent cleanup
  that removed runs writes last-cleanup.json in the history root with UTC
  time, run IDs, reasons and logical bytes. It contains no guest output.


## Pending maintenance

Run on Proxmox. Use the installed labctl command.

    labctl pending
    labctl pending host
    labctl pending builder gateway --json

This reads current state without invoking wrappers, refreshing package indexes,
writing run history, changing holds or rebooting. Stopped and disabled targets
are skipped. A nonzero exit indicates incomplete observations or a planning
problem. A positive flag or a newer package alone does not change the exit code.

- The reboot flag is /run/reboot-required. Its optional .pkgs companion is
  read separately. Missing or unreadable details cannot clear a positive flag.
  An absent flag is no guarantee that a reboot would have no effect. LXC
  markers describe container userspace. Check the host separately for kernels.
- On Debian and Ubuntu VMs, `labctl pending --group vm` also compares the
  running release with the primary image linked by `/vmlinuz` or
  `/boot/vmlinuz`. Both links must agree if present. Labctl checks for
  nonempty image and initrd files under /boot and fully installed linux-image
  packages for both releases. The release and package version must both
  advance under Debian version ordering within the same kernel flavour.
  Labctl never picks the highest file in /boot. A custom bootloader can
  select a different image.
- **Reboot required** means the OS set its flag. **Reboot recommended
  (newer kernel)** indicates a verified newer primary image without a
  confirmed flag. An unsupported layout or incomplete comparison provides
  no independent reboot recommendation. Proxmox and LXC retain flag-only
  detection. No needrestart integration, APT hooks or guest setup is needed.
- VM snapshots store `kernel.state` (current, newer or unknown), the running
  release and, when verified, the primary target and package versions.
  The existing flag and flag transition retain their original meanings.
  The kernel check reuses the local APT cache in the same observation.
- Package candidates use local APT policy and Debian version comparisons.
  Stale or partial lists can miss updates. The report cannot tell whether
  a package was deferred by dependency resolution, phasing or another cause.
  Only an explicit package selection of hold counts as held. A hold may exist
  even without a newer version, so counts can overlap and must not be added.
- Python 3 and python3-apt are optional reporting capabilities on a target.
  Missing Python or lost transport yields unknown. Missing APT bindings or
  missing package indexes leave package counts unknown. No dependency is
  installed automatically. Each list shows up to 24 entries plus total counts
  for newer candidates and holds. Unavailable details are null in JSON.
- Confirmed guest jobs record before and after samples
  under observations in result.json and summary.json and in the event stream.
  The before sample precedes index refresh. A change does not establish why
  it occurred. If the last check fails, an earlier positive request remains
  visible as unverified. Boot ID changes are recorded separately when known.
  Use history for summaries or history --json for details. Older entries
  without observations remain readable. Update success and failures stand
  independently of these observations. No automatic retries or remediation.

## OS lifecycle

Use `labctl pending` on Proxmox for the fleet, or narrow the
selection with `labctl pending proxy builder --json`.
Each observed item's `observation.lifecycle` contains the assessment.
Guest jobs save it before and after maintenance.
`history` displays the stored final assessment. Use `history --json`
for both observations. Old runs without lifecycle data stay unclassified.

The existing probe reads ID and VERSION_ID through Python's os-release
reader. It sends no release file contents beyond those fields. The host
uses the Debian and Ubuntu CSV files from /usr/share/distro-info and
matches versions exactly, allowing Ubuntu's LTS suffix. It uses named
columns and never estimates dates. No online lookup or additional guest
installation is needed. The Proxmox host entry covers only its Debian base.

| Status | Meaning |
| --- | --- |
| supported | Standard release support with over 180 days left |
| lts_only | Debian public LTS with over 180 days left |
| expiring | 0–180 days left in the reported standard or LTS phase |
| expired | The public support period has ended. Paid coverage is unverified. |
| unknown | The identity, source or relevant dates could not be established reliably |

Dates are inclusive UTC calendar dates. The day after standard support ends,
Debian moves to public LTS if its dates are known. Ubuntu LTS uses its
standard end date. No subscription or individual package coverage is
inferred. An expired OS can still have a successful package update.

Keep distro-info-data current through normal host package updates. The host
records the installed version and checks the local APT candidate once per
invocation. A newer candidate makes the result unknown with reason
`outdated_source`. An unavailable comparison is marked freshness unknown.
A matching cached candidate cannot detect an upstream change absent from
local indexes. Review uncertain results against the official
[Debian releases](https://www.debian.org/releases/) and
[Ubuntu release cycle](https://ubuntu.com/about/release-cycle).
Unknown or expired support alone never changes an exit code, initiates a
release upgrade or causes a retry.

## Reporting priorities

Identify a single target in the header. Repeat information only when it
helps a decision or restores context, such as identifying a batch result or
a standalone log entry. Keep impact, estimates and zero counts visible.
Leave fixed implementation details in help or documentation unless they
change the decision. Give Labctl text a two-space margin and use whitespace
between sections. Keep session shortcuts in help. Preserve raw package and
application output in the private logs.
Successful results omit exit zero. Failures retain their exit codes.

A yellow reboot notice omits package names. Logs, pending reports and history retain them when known. Missing evidence
is reported separately. Batch runs collect these notices in the final summary
and keep them in individual logs. History shows the state at update end.
Use `labctl pending host` to check the current state. Only eligible guests
enter the optional reboot review. These display rules do not alter reboot
eligibility or the structured severity fields.

For confirmed host and guest runs, the terminal shows job states and
elapsed time. The final observation summary only adds warnings and
urgent findings. No verbose switch is needed.

- **Urgent** — public release coverage has expired. Verify any extended
  entitlement before acting.
- **Warning** — support ends within 180 days, coverage or data freshness is
  unknown, a reboot flag remains, a newer VM kernel is verified, packages have newer candidates, explicit
  holds exist, or a check could not be verified. Show up to three names per
  package category. A hold can be intentional.
- **Information** — supported releases, Debian LTS outside the warning
  window, absent or cleared reboot flags and zero counts stay available
  in deliberate reports. They add no lines to a normal run summary.

Use `labctl pending` for all current observations. Use
`labctl history` for all recorded runs and compact final observations.
Add `--json` to either command for the stored fields and bounded detail lists.
Old history entries have no invented observations. Priority affects display
only. Raw guest progress is passed through without parsing or suppression.

### Observation and finding reuse

A pending report probes each eligible target once. Each real guest job
still samples before and after maintenance to detect changes. Severity is
assigned once from the final sample. The lifecycle source check runs at most
once per command and each needed distribution table is parsed at most once.
A failed table read stays unavailable until the next command. Dates are
evaluated at observation time. No guest state is cached across commands.

Each observed item in `pending --json` has a `findings` list alongside its
`observation`. A new run stores findings next to the before/after observations
in the final event, result and summary. Each finding has a target, category,
severity (info, warning or urgent) and status. Lifecycle findings include days
remaining. Package findings include candidate and hold counts when available.
The reboot status records the current flag. The change relative to the earlier
flag stays in observations. An unavailable sample produces one warning.

The priority column shows the highest observation severity. The execution
status remains separate. A failed command can still have routine observations.
`history --json` returns the saved findings without new probes or policy
evaluation. Older runs without findings display a dash for priority.
