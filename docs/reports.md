# Inspect maintenance results

Use pending reports to decide what needs attention now. History shows what
Labctl recorded during earlier runs, even for guests since removed.

| Question | Command |
| --- | --- |
| [What remains to do?](#pending-maintenance) | `labctl pending` |
| [What happened on one guest?](#run-history) | `labctl history web` |
| [Which runs had urgent findings?](#reporting-priorities) | `labctl history --priority urgent` |
| [What happened after a host restart?](recovery.md) | `labctl history --boots` |
| [Are services ready now?](health.md) | `labctl health web -v` |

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

Use `labctl history web --json` to compare `preparation_seconds` (the package
preview, including any refresh) with `duration_seconds` (execution including
preflight and verification). Both exclude time waiting for confirmation.
Preparation measures each target’s preview call, excluding time queued
for a worker and dashboard updates. Overlapping previews can add up to
more than the elapsed time. Older records omit the preparation field.

History shows job duration (including preflight) and the last recorded
runner stage when available. A dispatch means the runner reached the handoff.
It does not confirm each individual action ran. JSON includes the expected
actions and possible interruption captured at confirmation. These fields
remain absent for older records. Reading history never contacts guests.

`not_started` means the updater never launched. This includes a guest
that passed preflight just as another job halted the queue. A failed
preflight shows `failed` at `preflight_result`. If a worker raises an
unexpected error, Labctl records its outcome as `unknown`, lets running
peers finish and saves their results before surfacing the error.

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
only. Raw guest output stays in the private log.
