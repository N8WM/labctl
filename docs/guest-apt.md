# Fresh APT previews

Use this option to see current guest package counts before confirming
`labctl update`. Labctl refreshes indexes once and passes a
single-use receipt to the guest updater. Declining the update leaves the
refreshed indexes in place. Keep the default cached preview if the guest
cannot consume receipts. `labctl plan web --packages` always uses cached indexes.

## Enrollment and rollback

1. Back up the installed wrapper, permissions, guest helpers and host inventory.
   Verify the guest copy against the reviewed source. Work on one guest at a
   time. The guest remains authoritative.
2. Install [`guest_prepare.py`](../updater/guest_prepare.py) as a root-owned executable and [`apt_probe.py`](../updater/apt_probe.py) as
   root-owned source in `/usr/local/libexec/labctl/lib`. Keep the directory
   and files non-writable by non-root users. Use the normal transport identity.
   Confirm any necessary sudo permissions separately. Never grant generic
   shell or Python sudo access. The helper only accepts prepare with the
   approved digest or consume inside the privileged wrapper.
3. Incorporate [refresh.sh](../updater/guest/refresh.sh) at the existing
   strict refresh step in your Bash wrapper. It accepts LXC argument pairs
   and reads a single VM receipt from stdin with a five-second timeout.
   If the wrapper already reads the receipt, keep forwarding the normalized
   argument pair. Preserve stdin and arguments across re-exec. The snippet
   ships with the release and requires no separate installer or version.
   Direct calls without arguments still use the wrapper's own refresh. Verify syntax, the wrapper digest and lock
   behavior. Check service-specific validation and failure handling.
4. Use [file review](configuration.md#review-guest-files) to record the wrapper and both helper digests. Set `fresh_preview = true` above `[guest.files]`.
   During an approved maintenance window, inspect the fresh preview and
   decline confirmation to test preparation without running the upgrade.
5. To roll back with no active run, remove enrollment, restore original
   wrapper bytes and modes and restore any prior helper files. Remove only
   newly introduced helper and runtime files. Recheck the inventory and
   guest mirror. APT indexes refreshed during preview can remain in place.

## VM access review

Allow only the reviewed helper and exact wrapper arguments needed by the
configured account. Review sudo policy and inventory digests together when
the wrapper changes. Preserve restrictive ownership and validate with visudo.
VM wrappers read one line on stdin with a timeout when invoked with the
single `--prepared` option. This keeps the receipt out of sudo command arguments.
Transport process arguments can still contain the ephemeral value. Treat
process inspection and system logs as sensitive. The wrapper validates the
format before work and consumes the proof under the existing guest lock.
No arguments still perform a strict refresh.
Use `sudo -n -l` to check argument permissions. Never probe an unverified wrapper
by invoking it with prepared arguments.

## How the receipt works

The host holds the maintenance lock during preparation and releases it
while you decide. Preflight and identity checks still run before dispatch.

The helper verifies the installed wrapper, requires a strict successful refresh,
simulates using the same guest APT policy as the cached preview and returns a
random one-use receipt. The host keeps the receipt in memory. The guest keeps
only its hash and input fingerprints in a private directory under /run.
Each subsequent preparation invalidates the previous receipt, even if refresh
fails. Cancelled attempts retain at most one unusable record until replacement
or reboot. Never copy a receipt into a command or a log.

Immediately before dispatch the host checks the wrapper digest again inside
the guest. The wrapper consumes the receipt inside its normal maintenance lock.
Changes in tracked file identity, timestamps or sizes stop the update. Tracked
paths cover the standard Debian/Ubuntu APT configuration and index locations,
dpkg status and updates, extended states, machine and boot marker metadata,
the wrapper and both helper files. A changed or missing receipt requires a
new run and confirmation. No time window, fallback dispatch or automatic retry.

The metadata check assumes trusted administrators and standard paths. It is
not a guarantee against concurrent changes after verification. APT simulations
do not reserve packages. Avoid competing package maintenance and do not rely on
a long-detached preview for current repository contents. Review nonstandard
paths, symlinks and custom APT settings separately before enrollment.
