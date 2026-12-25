# Run maintenance

Preview a maintenance run, then start it with one confirmation for the
selected targets. Run as root on the Proxmox host after [guest setup](configuration.md).

| Scope | Read-only preview | Interactive update |
| --- | --- | --- |
| One guest | `labctl plan web` | `labctl update web` |
| Selected guests | `labctl plan web builder` | `labctl update web builder` |
| All eligible guests | `labctl plan guests` | `labctl update guests` |
| Host only | `labctl plan host` | `labctl update host` |
| Host and eligible guests | `labctl plan` | `labctl update` |

**Check the displayed targets before confirming.** A single guest defaults
to yes when all files are covered. Host and batch updates default to no. Reboots always require separate
approval. Labctl does not back up application data for you.

If disconnected, use `labctl status` and `labctl attach` to [rejoin the session](#single-guest-maintenance).
See [package previews](#package-preview-before-confirmation), [guest batches](#guest-batches),
[host maintenance](#host-maintenance) or [combined maintenance](#combined-maintenance)
for what happens after you choose a scope.

## Before you start

Replace `web` with your inventory name. These commands inspect the target
without running its update.

```sh
labctl status
labctl plan web --packages
labctl preflight web
labctl health web -v
labctl pending web
```

[Preflight](health.md#preflights) checks update readiness. Health checks
service availability. Updates always run their own preflight.

Check for an existing session first. A new update command rejoins it without
adding targets. Check the [health results](health.md#post-update-health) and [pending work](reports.md)
before deciding whether to proceed.

## Redirect output

For recurring outage and recovery alerts, see [scheduled checks](health.md#scheduled-checks).

Save a report with `labctl health --json > health.json` or pipe it to
another command. Redirected reports omit colors and live dashboard frames.
Diagnostics go to standard error. Check the exit status even when the JSON
is valid. A report can include failed checks.

If a reader such as `head` closes its pipe early and Labctl detects the
closed pipe, Labctl exits quietly with status 141. With `pipefail` enabled,
the shell can report this status even when the reader succeeded.

`labctl update` and `labctl attach` require terminal input and output.
Piping `yes` into an update cannot approve it. Use `labctl status --json`
to observe a managed run. Closing that reader leaves the run alone.
Rejoin with `labctl attach` to see the result.

## Single-guest maintenance

Run `labctl update web` in an interactive terminal. Verify the target before
confirming. From SSH, Labctl starts or rejoins a dedicated tmux session.
Repeating the command with another guest cannot queue a second run.
Inside an existing tmux session, Labctl runs directly there when no managed session exists.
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

Labctl acquires the host maintenance lock, rechecks identity, runs the
appropriate preflight, revalidates eligibility and records output from the installed
guest updater. It does not perform its own backup of application data.
Ctrl-C before dispatch cancels. During an upgrade the runner defers ordinary
interrupts to let the job finish. A hard disconnect may still leave remote
work running. Check the log and actual state before retrying.

Each confirmed attempt writes a separate private UTC-stamped log in
/var/log/homelab-updater/. See [history retention](reports.md#history-retention). Treat guest
output as sensitive. A zero exit confirms wrapper success only. Check the OS
support lifecycle and application behavior separately.

## Package preview before confirmation

The single-guest confirmation screen identifies the guest, CT or VM number and Proxmox
node. It lists planned actions and any known interruption, then shows APT
upgrade counts, new packages and archive size. Provisional counts carry an
estimate note. Index handling is automatic and recorded in history. Narrow terminals
show stacked values. Review the target, especially after reattaching.
Enter accepts the capitalized choice. Single guests use [Y/n] when covered
and [y/N] with untracked files. [Review guest files](configuration.md#review-guest-files)
before accepting unexpected changes. Labctl rechecks the code directory
before the fresh helper, update preflight and upgrade. A late change blocks
that dispatch and leaves running work alone.

A batch shows common work once, then each target, ID, APT counts, archive MB and possible
interruptions. A tilde indicates an estimate, + marks new packages and ? means
unavailable. Application work can still run when APT shows zero. At the prompt,
enter d for actions and package details without repeating preparation or
authorizing anything. The batch runner asks once
with [y/N] before any upgrade. Yes covers all displayed eligible guests.
Enter declines the entire batch. There are no per-guest prompts, even when
only one guest remains eligible. Empty batches do not prompt.

Answer y, yes, n or no in either case. Invalid input repeats the question
without repeating preparation. Ctrl+C and end of input cancel before dispatch.
See [optional reboot review](recovery.md#optional-reboot-review) for the separate post-update decision.

Interactive previews use the terminal palette. Bold highlights the target and
figures, cyan identifies labels and yellow marks potential interruptions or
missing evidence. Color carries no unique information. Set NO_COLOR=1 before
starting a session for plain text. Redirected output and dumb terminals use
plain text. Reattaching displays the existing session's formatting.
The default for existing wrappers is a cached estimate. An unavailable estimate
is explicitly marked and the ordinary guest refresh still runs after confirmation.
No package count can suppress backups, Docker pulls or service checks.

Guests explicitly enrolled for [fresh preparation](guest-apt.md) instead
refresh indexes and simulate before the prompt. Cancellation leaves the refreshed
indexes in place. A failed preparation blocks dispatch. A stale confirmation
requires a new run. Never send preparation flags to an unreviewed wrapper.
The confirmation event stores the estimate and its source, excluding the receipt.

## Guest batches

Start with `labctl plan guests` on Proxmox. To narrow the preview,
replace guests with exact service names separated by spaces. For example,
`labctl plan storage worker` previews two containers.

**Real maintenance** uses `labctl update storage worker` for that
pair or `labctl update guests` for all eligible guests. Enrolled
guests can refresh indexes before approval. Up to four guests prepare at once by default.
Stopped and disabled guests stay excluded even if they start later. Resolve
blocked or unknown targets before trying again.

One [y/N] covers the displayed selection. After approval the runner takes the
maintenance lock. By default, up to two guest updates run at once. The
runner picks ready guests in inventory order as slots open. Configure
[concurrency](configuration.md#concurrency) and
[update prerequisites](configuration.md#update-order) before running
wrappers that need a particular order. Each guest
gets a fresh identity and eligibility check before dispatch. A changed target
cannot be silently substituted. A confirmed failure blocks dependent jobs, allows unrelated jobs to run
and makes the batch exit nonzero. An uncertain outcome stops further launches.
Ctrl+C lets running upgrades finish and prevents further dispatches.
No automatic retry, resume or reboot. Inspect history before starting a new run.

The [session controls](#single-guest-maintenance) apply to both modes.
Rejoining never appends targets to an existing session. Each approved guest
gets a private run directory with a shared batch_id in its metadata. Use
`labctl history --json` to correlate results after disconnects.
The final dashboard lists target outcomes and elapsed times, then counts successes among approved targets. Actionable alerts follow, including those from successful guests.
Severity does not affect order or approval.

## Host maintenance

Use `labctl plan host --packages` for a read-only simulation from
cached lists or `labctl health host -v` for the package audit and service checks.

**Real maintenance** starts with `labctl update host`
as root on Proxmox. Use `labctl status` to see whether an existing
managed session will be rejoined. Rejoining never changes its target.

1. The host coordinator verifies the local node, acquires the shared lock,
   checks dpkg and refreshes APT indexes once. The lock covers the prompt.
   A failed refresh or unverified simulation stops the run.
2. Review the upgrade count, additions and download estimate before accepting.
   Automatic cleanup is separate from the estimate. Enter defaults to cancellation at [y/N].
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
verified reboot request can offer a separate restart. See [reboot review](recovery.md#optional-reboot-review).

## Combined maintenance

**`labctl update` can upgrade Proxmox and every eligible inventory guest.**
Bare `labctl` shows help. Use `labctl plan` for a read-only scope preview.
An open managed session takes precedence. Rejoining never expands it.

1. Check eligibility and guest files before refresh. Skip stopped and disabled guests.
   Resolve blocked, mismatched or unavailable targets before proceeding.
   If all guests are parked the approval covers only the host.
2. Under the maintenance lock, audit the host, refresh its indexes and
   simulate its guarded upgrade. Prepare up to four guests at once by default. Failed
   required previews cancel the batch. The lock is released for review.
3. Check the host and guest impacts and APT estimates. Application work may
   still run with zero packages. Enter d for details from the same preview.
   One [y/N] covers all displayed work. Enter declines.
4. Reacquire the shared lock. Revalidate the host package plan, run the
   existing host job, then run the [guest batch](#guest-batches).
   Each target retains its own log and outcome under the same batch_id.
   Use `labctl history --json` to correlate them.

| Event | Scheduling decision |
| --- | --- |
| Confirmed host upgrade failure | Check host health. Skip guest upgrades and reboots. |
| Host plan changed or host preflight failed | Stop before dispatch. Skip guests. |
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

## Live dashboard

Interactive preparation, updates, preflights and health checks share one temporary
terminal view. The header shows the phase, resolved targets out of the
planned total and elapsed time. Stopped and disabled guests stay outside
the count. During preparation, UPGRADES counts APT upgrades. The approval
screen also shows additions, estimated download sizes and possible outages.

| Phase | What each row means |
| --- | --- |
| PREPARING | Queued, checking, then ready or unavailable. A required preview failure blocks approval. |
| UPDATE | Preflight, updating, then verifying while Labctl collects final observations. Complete means the job succeeded. |
| PREFLIGHT | Checking, then maintenance readiness for each target. |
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
Plain terminals get line output. Redirected health and preflight reports and JSON have
no live display. NO_COLOR suppresses color and emphasis.

Raw updater output goes directly to the private output.log in each target's
run directory. Failures show the log path. See [run history](reports.md#run-history).
Verifying collects maintenance evidence. Run `labctl health` for an
independent service check. The dashboard does not schedule extra probes.

## Select targets

Run `labctl` for help or `labctl plan --help` for preview options. Read-only
views deduplicate guest names in inventory order. Use distinct names for an
update. The targets `host` and `guests` each stand alone.

Use --group with lxc or vm to filter
list, plan (including --packages), preflight, health or pending. These groups
follow inventory transport automatically. They exclude the
host and preserve ordering and normal eligibility checks. An empty group
stays empty. Group selection cannot launch maintenance, attach to a session,
or be combined with named targets or offline history.

```bash
labctl plan --group lxc
labctl list --group vm
```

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

## Cached package simulation

On Proxmox, use `labctl plan --packages`
for the fleet or append names such as `gateway app`. Add --json for
structured results. Plain plan stays fast and local to Proxmox.

This opt-in preview contacts up to four eligible targets concurrently by default. It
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

For an unexpected result, start with [troubleshooting](troubleshooting.md).
