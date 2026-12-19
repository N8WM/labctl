# Guest APT preparation

Labctl accepts `labctl update web`, multiple names or `labctl update guests`. It can perform
real maintenance.
Plain plan and plan with --packages never prepare or consume receipts.

## Two paths

- Existing wrappers use an advisory cached simulation before the prompt and
  their normal strict refresh after confirmation. Missing cached estimates
  cannot silently turn into zero packages.
- Fresh preparation is opt-in through `prepare_sha256` on the inventory entry.
  Use the lowercase SHA-256 of a reviewed prepared wrapper. Keep it equal to
  the wrapper digest in check_files if present. Never set it on an old wrapper.
  The host checks eligibility under the maintenance lock and calls a dedicated
  helper with the expected digest. Only preparation refreshes the indexes.
  The host releases the lock while waiting for the operator. Preflight,
  final identity checks, guest locking, package audit, cleanup and application
  stages remain in the normal execution path.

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

## Enrollment and rollback

1. Back up the installed wrapper, permissions, guest helpers and host inventory.
   Verify the guest copy against the reviewed source. Work on one guest at a
   time. The guest remains authoritative.
2. Install guest_prepare.py as a root-owned executable and apt_probe.py as
   root-owned source in /usr/local/lib/homelab-updater. Keep the directory
   and files non-writable by non-root users. Use the normal transport identity.
   Confirm any necessary sudo permissions separately. Never grant generic
   shell or Python sudo access. The helper only accepts prepare with the
   approved digest or consume inside the privileged wrapper.
3. Incorporate updater/guest/refresh.sh at the existing strict refresh step.
   Preserve argument forwarding through re-exec and handle --prepared in
   option parsing without entering check-only mode. Keep standalone operation
   independent of the helper. Verify syntax, the wrapper digest and lock
   behavior. Check service-specific validation and failure handling.
4. Enroll the reviewed digest. First verify the preview with execution
   disabled. Test real upgrades only during approved maintenance. Update the
   guest mirror after verifying installed contents.
5. To roll back with no active run, remove enrollment, restore original
   wrapper bytes and modes and restore any prior helper files. Remove only
   newly introduced helper and runtime files. Recheck the inventory and
   guest mirror. APT indexes refreshed during preview can remain in place.

## VM access review

Allow only the reviewed helper and exact wrapper arguments needed by the
configured account. Review sudo policy and inventory digests together when
the wrapper changes. Preserve restrictive ownership and validate with visudo.
VM wrappers read one line on stdin with a timeout when invoked with the
single --prepared option. This keeps the receipt out of sudo command arguments.
Transport process arguments can still contain the ephemeral value. Treat
process inspection and system logs as sensitive. The wrapper validates the
format before work and consumes the proof under the existing guest lock.
No arguments still perform a strict refresh. --check-only stays separate.
Use sudo -n -l to check argument permissions. Never probe an unverified wrapper
by invoking it with prepared arguments.
