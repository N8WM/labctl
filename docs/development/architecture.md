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
   `jobs.py`, `execution.py` and the [transport adapters](transports.md).
   A lost acknowledgement must never trigger a second launch.
4. `history.py` stores the result. Keep dispatch, verified completion and
   service health distinct. `postupdate.py` handles automatic health checks.
   `reboots.py` and `postboot.py` use boot evidence and bounded recovery checks.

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
