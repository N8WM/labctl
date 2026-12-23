# Architecture

Start at `bin/labctl`. The entry point resolves its own release directory and
passes it to `updater/cli.py`. A checkout uses the same site inventory, logs
and maintenance lock as the installed command on that host.

## Follow an update

1. `inventory.py` validates the ordered guest list. `planner.py` checks
   Proxmox resource identity and eligibility. A plan never authorizes execution.
2. `preparation.py` collects estimates and `confirmation.py` presents the
   decision. Preserve the distinction between cached and fresh APT data.
   Recheck eligibility and package evidence before dispatch.
3. `sessions.py` manages tmux. `single.py` coordinates the approved targets.
   `host.py` runs guarded host maintenance through `host.sh`. Guest jobs use
   `jobs.py`, `execution.py` and the [transport adapters](#transport-adapters).
   A lost acknowledgement must never trigger a second launch.
4. `history.py` stores the result. Keep dispatch, verified completion and
   service health distinct. `postupdate.py` handles automatic health checks.
   `reboots.py` and `postboot.py` use boot evidence and bounded recovery checks.

## Guest footprint

[Schema 1](../../updater/footprint.toml) ships in the host package.
`updater/footprint.py` validates and caches an immutable layout when
inventory loads, before guest contact. Invalid layouts stop inventory
operations. Help, version and release repair do not require a usable layout.
Never fall back to guessed paths.

- `code_root` is the one guest tree eligible for recursive discovery.
  The command and APT groups identify known roles relative to that root.
  Configuration entries identify exact absolute guest paths.
- Required schema keys describe the layout. Guest files are required only
  when the operation needs them. Keep permissions, execution identity,
  arguments, timeouts and receipt handling in the existing adapters.
- Preserve the host health path separately. Test standalone guest helpers
  and the receipt consumer against the resolved layout. Guests must work
  without a host checkout or a copy of the manifest.

A role or path change requires updating the loader, consumers, fixtures and
migration guide together. Bump the schema for incompatible meanings.
Keep runtime state and operator policy outside the release manifest.

[Site rules](../capture.md#site-capture-rules) are separate from the
release layout. Load `capture_policy` once with the full inventory before
selecting content. Use `Selection.candidate` as a filter before requesting
bytes. Keep guest, site and release rules separate. Evaluate in that order
with exclusions first at each level. Keep the union of exact paths for
discovery, including exceptions below otherwise excluded directories.
Do not prune such paths based only on a parent match.
A candidate still needs file safety checks, bounded reads, secret
screening and review. Only the code root can be traversed recursively.
Inspect exact paths individually. Never apply content exclusions to the
integrity file set or use them to authorize guest commands.

### Read-only discovery

Pass `capture_policy.load(guests)[guest.name]` to
`discovery.discover(guest, selection)` using the full inventory for policy
validation. The adapter checks Proxmox identity and state, then sends one
bounded probe using the normal LXC, SSH or QGA account. The QGA process drops
to the configured account. The probe uses the shared trust predicates and
directory descriptors. There is no guest installation or persistent state.

Consume the sorted entries only after checking the report state. A
`complete` report can include missing or excluded paths. Compare those with
the required set and reviewed evidence separately. An `ok` entry with
`candidate=False` can provide a digest but must not be copied. The
`incomplete` state retains diagnostic rows for unsafe, inaccessible or
changing paths. Transport errors, malformed replies and limits yield no
entries. See [limits and states](../capture.md#guest-file-discovery).

Discovery is neither an atomic snapshot nor authorization. A guest controls
its own replies. Validate safety and identity again at capture or dispatch.
Keep comparison, review and writes outside discovery.

[Guest file review](../configuration.md#review-guest-files) uses a code-only
selection. Concurrent reviewers share an in-flight Proxmox inventory
request. Each guest still gets its own identity and power checks and file
scan. When the request finishes, the next lookup reads Proxmox again,
including after a failed request. This sharing ends at the review gate.
Fresh APT preparation and update dispatch retain their own live checks.
The entire selected fleet passes review before package preparation.
The run carries a transient fingerprint of filenames, modes, sizes and
digests. Guest guards rescan immediately before dispatch and reject a
different set or an incomplete scan. This narrows the window for concurrent
changes. It cannot prevent edits after the guard hands off to a script.
Only inventory supplies durable evidence. Normalize older entries at load time.
Use the guest's files table for digest resolution. Health reads only its
own digest and checks the descriptor it executes. Manual preflight checks
declared files and takes a fresh full-tree snapshot under strict coverage.

[Manual capture](../capture.md) calls `discovery.fetch` separately for changed
candidates. It uses the same probe with a single exact path. The host checks
the result against discovery before review. `mirror` owns private Git checks
and atomic replacement for both capture commands. Keep routine drift checks
read-only and independent of the mirror's working tree.

## Design proposals

- [Guest workflows](guest-workflows.md) compares ways to organize guest scripts and report steps.
- [Backup coordination](backups.md) describes how a guest can protect a change and report recovery evidence.

## Transport adapters

`labctl health` uses the same service probes as scheduled and post-update
checks. `labctl preflight` uses the host audit and guest probe shared with
`jobs.verify`. Standalone probes use direct transports. Maintenance and
internal rehearsals (`jobs.trial`) stream output through the batch engine,
including the detached QGA worker. Rehearsals
share the host maintenance lock, recheck guest identity and state, and skip
stopped or disabled targets. The guard passes the validated optional script path to the
probe in the same guest process. Only an absent, unpinned script permits a
basic result. Never infer hook support from the inventory or call the updater
to test it. See
[preflight coverage](../health.md#preflights) for the distinction.

The upgrade callback contains real maintenance commands. Do not invoke it manually or run
updater/host.sh directly. Use [update host](../usage.md#host-maintenance) for the local host, separately
from the guest scheduler. The host update streams without a fixed kill
deadline. Remote transport timeouts are unchanged.

| Route | Work observed by execution.batch |
| --- | --- |
| Host | Separate APT script with audit and check. It never starts guest dispatch. |
| LXC | pct exec with a fixed updater path. |
| SSH | Strict host key checking and noninteractive sudo, with connect and keepalive limits. |
| QGA | One systemd transient unit, using the configured VM account and noninteractive sudo. |

The QGA worker disables systemd argument expansion to preserve shell expressions
in the probe. A guest must support systemd-run --expand-environment=no for this
adapter. Check that before migrating each VM. Jobs spool private files in per-job directories
under `/run` with the prefix `guest-update-` inside the guest. The host observes byte offsets,
resumes reads after lost polls and drains output before accepting the atomic
result. Losing the launch acknowledgement never causes a second launch.
Cleanup failures produce a warning. If uncertain, inspect the unit and result
in the guest before considering another run.

Stream handling forwards bytes immediately. A zero exit with a guest wrapper’s
missing-installation message is treated as a failure. The detector retains
up to 8 KiB of the current line between chunks. A confirmed guest failure
allows subsequent jobs. A host failure, observation timeout, SSH exit 255 or
unverified QGA completion stops subsequent dispatch. A cooperative stop takes
effect at the next job boundary. Hard interruption can leave remote work running.

See [transport configuration](../configuration.md#choose-a-transport),
[single-guest maintenance](../usage.md#single-guest-maintenance) and [offline tests](testing.md).

## State and compatibility

The release lives under `/opt/labctl/releases`. The `current` and `previous`
links support activation and rollback. Site files under `/etc/labctl` and
records under `/var/log/homelab-updater` outlive a release. Keep old records
readable and test missing fields. See [operator reports](../reports.md).

## Terminal output

Identify a single target in the header. Repeat information only when it
helps a decision or restores context, such as identifying a batch result or
a standalone log entry. Keep impact, estimates and zero counts visible.
Leave fixed implementation details in help or documentation unless they
change the decision. Give Labctl text a two-space margin and use whitespace
between sections. Keep session shortcuts in help. Preserve raw package and
application output in the private logs.
Successful results omit exit zero. Failures retain their exit codes.

## Observation and finding reuse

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
