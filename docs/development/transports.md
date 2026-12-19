# Transport adapters

The health subcommand uses direct
probes. An internal rehearsal (jobs.trial) runs the same reviewed probes
through the batch engine, including the detached QGA worker. Rehearsals
share the host maintenance lock, recheck guest identity and state, and skip
stopped or disabled targets. Basic probes confirm availability only. See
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

## Related guides

See [single-guest maintenance](../usage.md#single-guest-maintenance).

See [transport configuration](../configuration.md#choose-a-transport) and
[offline tests](testing.md) for prerequisites and verification.
