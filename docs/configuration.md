# Configure the inventory and enroll a guest

Run the Labctl commands on the **Proxmox host** as root. Install the guest
scripts **inside the guest**. Start with one running guest and review its
backup and recovery procedure before allowing updates.

Edit `/etc/labctl/inventory.toml`. The host is
implicit. Add one `[[guest]]` table per container or VM in the order you
want guests updated. Keep at least one entry. A disabled example is enough
for host-only maintenance.

## Choose a transport

Replace the disabled example with the entry for your guest.
Use the exact Proxmox name and numeric ID. Keep the entry disabled until
you have prepared the guest.
For a VM choose either SSH or the QEMU Guest Agent (QGA).

```toml
[[guest]]
name = "web"
id = 900
transport = "lxc"
enabled = false

[[guest]]
name = "builder"
id = 901
transport = "qga"
user = "operator"
enabled = false

[[guest]]
name = "storage"
id = 902
transport = "ssh"
user = "operator"
address = "192.0.2.2"
enabled = false
```

| Transport | Access to prepare |
| --- | --- |
| `lxc` | Proxmox runs the guest command with `pct exec`. Omit `user` and `address`. |
| `qga` | Enable the agent in Proxmox and start it in the VM. Supply `user` and omit `address`. Check support for `systemd-run --expand-environment=no`. |
| `ssh` | Supply `user` and a unique IPv4 `address`. Verify the host key independently and test noninteractive access from the host. |

Names begin with a lowercase letter and contain lowercase letters, digits,
underscores or hyphens. The names `host`, `guests`, `sync` and `add` are
reserved. Both names and IDs must be unique. IDs range from 100 to 999999999.

Omitting `enabled` enables the entry. Set it to `false` to exclude a guest
even when running. Labctl skips stopped guests during maintenance. Startup
checks separately report a missing guest expected to start at boot.

Run `labctl list` to check the file, then [prepare guest access](#prepare-the-guest)
before enabling an entry. Keep private inventory and mirrors outside the
Labctl source tree.

## Prepare the guest

Review what the wrapper does when called without arguments. It must be safe
to run unattended after approval, signal failures with a nonzero exit and
avoid printing credentials. Running it directly can change the guest.
For a non-root VM account, check that the required operations work via
noninteractive sudo. Limit permissions to the reviewed commands.

Install the guest scripts in `/usr/local/libexec/labctl/`. Start with
`update` alone. No guest manifest or inventory switch is needed.

| File | When Labctl uses it |
| --- | --- |
| `update` | After approval and successful preflight. Running it directly performs maintenance. |
| [`preflight`](#standalone-preflight) | Optional read-only prerequisites for a guest update |
| [`health`](health.md#guest-health) | Optional service checks, independent of maintenance |
| `lib/` | Private helpers, including the two files for [fresh APT previews](#guest-apt-preparation) |

The [shipped footprint](../updater/footprint.toml) defines these paths.
Labctl reads it from the active host release. Leave it unchanged. No site
file is needed to inherit the defaults. Explicit capture also checks the optional workflow file.
Sudoers capture requires an explicit include. Neither file is executed. See [site capture rules](#site-capture-rules)
for optional host settings.

Other commands such as `backup` run only when your own scripts call them.
The operator owns these files and access rules. Host uninstall leaves them
in place. For existing deployments, follow [migration](#migrate-guest-scripts).

### Standalone preflight

Install `preflight` only when the guest has extra prerequisites. For example,
a guest that requires a mounted backup destination could use this script.

```sh
#!/bin/sh
set -eu
/usr/bin/mountpoint -q /srv/backups
```

Labctl runs it as guest root without arguments or interactive input. Exit
zero to proceed. A nonzero exit, unsafe path or five-minute timeout blocks
that guest. Use absolute paths and keep diagnostics safe for maintenance
logs. Never refresh indexes, run backups or start updates here. Keep critical
safety checks inside the updater too, since it can be invoked directly.

For SSH and guest-agent VMs, allow only the exact no-argument command
for the configured account. This example uses the account `operator`.

```sudoers
operator ALL=(root) NOPASSWD: /usr/local/libexec/labctl/preflight ""
```

Check the rule with `visudo -c`. Run `labctl preflight web` on the host
with your guest name. Expect `pass` (`passed` in JSON) for a successful
script or `basic` when it is absent. [Pin the script](#optional-checks-and-fresh-previews)
if its absence must block an update.

### Check existing guest permissions

Before upgrading Labctl, inspect each guest with `namei -l /usr/local/libexec/labctl/update`.
Repeat for installed `preflight` and `health` scripts, declared helpers in
`files` and, on fresh-preview guests, for
`guest_prepare.py` and `apt_probe.py` under `/usr/local/libexec/labctl/lib`.
Use the guest's own root account as the owner, including inside containers.

- Every parent through `/` must be a root-owned directory. No component
  may be a symlink or writable by group or others.
- Use regular files with one hard link, readable by root and without setuid
  or setgid bits. Require owner execute permission on scripts, including
  declared commands. The APT probe is Python source and needs no execute bit.
- The transport account must be able to traverse directories and read any
  digest-pinned files. Keep sudo grants restricted to the exact commands.

Review unexpected ownership or contents against a trusted copy before
repairing individual files. Check shared directories with their administrator
before changing permissions. Avoid recursive permission changes. Verify with
`labctl preflight web` after substituting the guest name.

Labctl checks the paths inside the guest before preflight, fresh preparation
and update dispatch, even without hashes. It rechecks configured digests and
file identities before handing off to the original command. A failed check
blocks that operation. Labctl never repairs permissions or accepts an override.

Exact sudo rules require reopening the command by path. Avoid concurrent
administrative changes during maintenance. These checks assume trusted guest
root and system tools. Review dependencies loaded by custom scripts yourself,
including sourced files, interpreter imports and commands invoked by health
checks. Labctl cannot infer these from arbitrary script contents.

### Migrate guest scripts

The host uses one layout for every enabled guest. It never tries a legacy
command when a file is missing. The host's own `/usr/local/bin/health`
stays in place. Guest files and sudo grants are operator-managed.

1. Finish active sessions, including any waiting for confirmation. Record
   the monitoring state and pause scheduled checks during cutover. Save
   the current release, inventory, private mirrors, guest scripts, owners,
   modes and sudo rules. Keep the original files available for rollback.
2. Stage a root-owned sibling of `/usr/local/libexec/labctl` on each guest.
   Copy the reviewed `/usr/local/bin/update`, optional `health` and declared
   helper commands there. Move prerequisites out of `update --check-only`
   into `preflight` and replace its old sudo grant. Labctl never tries the
   old flag. If the checks are required, pin `preflight` before cutover.
   Update absolute paths, re-exec calls, helper
   imports and any embedded pins. Do not copy unrelated commands or link
   to the old tree. For fresh previews, install this release's two APT
   helpers under `lib/` instead of `/usr/local/lib/homelab-updater/` and
   update the receipt consumer using [the enrollment steps](#enrollment-and-rollback).
3. Check syntax, file permissions and dependencies. Prepare the new
   inventory separately. Recompute the `[guest.files]` digests
   from reviewed final bytes. Update exact sudo grants for all new paths,
   arguments and the **new wrapper digest** in the prepare command.
   Validate with `visudo -c`. A broad password-required grant can make
   `sudo -l` succeed without confirming noninteractive access.
4. With maintenance idle, acquire the host lock using
   `flock -n /run/home-server-update.lock bash` as root. Stop if busy.
   In the locked shell, rename each staged directory into its unused final
   location on the same filesystem and switch the reviewed inventory and
   grants. Keep unavailable guests disabled until migrated. If interrupted,
   restore the previous inventory and grants before resuming operations.
   Exit the shell before running the [host upgrade](updates.md#preview-and-install),
   which takes the same lock. Keep other operators and jobs paused throughout.
5. Run `labctl preflight web` and `labctl health web` for each migrated guest.
   Review and capture changed scripts privately. Discard old previews and
   start a new run for the next approved maintenance. Resume monitoring
   only if previously enabled. Retire old files and grants after acceptance.

For rollback, quiesce maintenance again. Restore the previous inventory,
scripts, permissions, grants and private baselines under the lock. Release
it before [rolling back Labctl](updates.md#roll-back). Verify the old
release and service checks before resuming. Never retry an interrupted
update based on a file move alone.

## Verify access

Set `enabled = true` when ready. Substitute your guest’s name for `web`.

```sh
labctl list
labctl plan web
labctl preflight web
labctl health web -v
labctl plan web --packages
```

Plain `plan` checks eligibility using Proxmox inventory. `--packages`
contacts eligible targets and simulates APT with cached indexes. It
doesn’t run the guest updater. A preview of zero packages can still
mean application updates are pending.

The real update can refresh APT indexes before confirmation.
See [maintenance](usage.md) for the full workflow.

## Describe planned work

Optionally add `actions = ["APT upgrade and cleanup", "Refresh application"]`
and `impact = "Dashboard"` to the guest entry before the `[guest.files]` table.
These are descriptive labels only. Review them when changing the wrapper.
Omit unknown actions. A newly enrolled guest still works without these labels.
Never include shell commands, credentials or private configuration.

## Optional checks and fresh previews

A minimal guest needs no extra fields. Two independent settings in
`[[guest]]` control maintenance. Put them before any nested tables.

| Setting | Default | Alternative |
| --- | --- | --- |
| `integrity` | `"warn"` lists untracked files and defaults the prompt to no | `"strict"` blocks untracked code |
| `fresh_preview` | `false` uses a cached estimate | `true` requires an [enrolled wrapper and helpers](#guest-apt-preparation) |

Use one `[guest.files]` table for reviewed SHA-256 digests. A mismatch
or missing reviewed file blocks updates in either mode. The table records
evidence for the whole tree. It never limits discovery to named paths.
Neither capture nor update writes this table.

## Review guest files

Before package preparation, Labctl checks every eligible guest's code
directory against the host inventory. This includes private helpers,
preflight and health scripts. Capture exclusions cannot hide code from
review. [Discovery limits and protected names](#guest-file-discovery)
apply. Keep secrets, caches and unrelated files outside this directory.
Configuration captures elsewhere are outside this comparison.

Run `labctl review web` on the host. This read-only command lists findings
and prints a proposed `[guest.files]` table for the entire code tree.
It needs no Git repository. An offline or incomplete scan cannot produce
a usable baseline.

| Finding | What to do |
| --- | --- |
| Changed | Inspect the modification. Restore the file or revise the reviewed digest. |
| Missing | Check the installation and whether the file was intentionally retired. |
| Untracked | Check the file before trusting it. This refers to inventory coverage, irrespective of Git status. |
| Unverifiable | Check guest identity, access, ownership, permissions and discovery limits. |

Changed, missing or unverifiable required files block the whole preview.
Strict mode also blocks new files until reviewed. Changing capture
exclusions cannot silence a maintenance finding.

### Enroll or migrate an inventory

1. Save the inventory and follow the [guest migration](#migrate-guest-scripts)
   steps. Compare actual guest contents against trusted copies. Run
   `sha256sum` on the reviewed files. A compromised guest can misreport them.
2. Use `labctl review web` to obtain the proposed table. Check every change,
   then place the table after all settings for that guest, before the next
   `[[guest]]`. Use quoted paths relative to `/usr/local/libexec/labctl`
   and lowercase digests. Remove retired files only after confirming removal.
3. Set `integrity = "strict"` for full coverage if desired. Enable
   `fresh_preview = true` only after reviewing `update`,
   `lib/guest_prepare.py` and `lib/apt_probe.py`. Helpers run before approval.
4. Run `labctl review web` and `labctl preflight web` again. Confirm service
   readiness with `labctl health web`.

Existing `check_files` and `prepare_sha256` settings load without rewriting
the inventory. When converting a guest, move all digests into `files`,
use `update` for the wrapper digest and replace `prepare_sha256` with
`fresh_preview = true`. For a previous `reviewed_files` table, also set
`integrity = "strict"` to preserve its coverage. Replace all old settings
for one guest together. Mixing formats within an entry is rejected.

For rollback, restore matching scripts, grants and the saved compatible
inventory before validating the previous release. Uninstall retains the
inventory and private [captures](capture.md).

## Configure reboot order

Guest [health scripts](health.md#guest-health) are automatically discovered
at /usr/local/libexec/labctl/health. Missing or failed checks prevent a reboot.
Review storage and writer dependencies before enrolling any guest.

Guests with reboot = "parallel" can run together, at most two.
Use reboot = "serial" to run alone. Omit reboot to exclude the guest. For a real ordering constraint, add one optional
line to the guest entry in /etc/labctl/inventory.toml before the `[guest.files]` table.

```toml
reboot_after = ["storage"]
```

This dependency example applies only when both guests are selected. It never
adds a guest, changes update order or changes Proxmox startup settings.
A failed prerequisite defers its selected dependents. Unrelated guests
continue after their own checks. Unknown inventory names and cycles are
rejected. Loss of shared Proxmox inventory, history write failures and
cancellation prevent new groups from starting.

See [reboot review](recovery.md#optional-reboot-review) for the checks before and after restart.

## Guest APT preparation

Use fresh preparation when you need current package counts before confirming an update.
Neither `labctl plan` nor `labctl plan web --packages` refreshes indexes or consumes receipts.

### Two paths

- Existing wrappers use an advisory cached simulation before the prompt and
  their normal strict refresh after confirmation. Missing cached estimates
  cannot silently turn into zero packages.
- Fresh preparation is opt-in through `fresh_preview`. Never enable it on
  a wrapper without receipt support.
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

### Enrollment and rollback

1. Back up the installed wrapper, permissions, guest helpers and host inventory.
   Verify the guest copy against the reviewed source. Work on one guest at a
   time. The guest remains authoritative.
2. Install guest_prepare.py as a root-owned executable and apt_probe.py as
   root-owned source in /usr/local/libexec/labctl/lib. Keep the directory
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
4. Verify the installed contents before enrolling the reviewed digest.
   During an approved maintenance window, inspect the fresh preview and
   decline confirmation to test preparation without running the upgrade.
5. To roll back with no active run, remove enrollment, restore original
   wrapper bytes and modes and restore any prior helper files. Remove only
   newly introduced helper and runtime files. Recheck the inventory and
   guest mirror. APT indexes refreshed during preview can remain in place.

### VM access review

Allow only the reviewed helper and exact wrapper arguments needed by the
configured account. Review sudo policy and inventory digests together when
the wrapper changes. Preserve restrictive ownership and validate with visudo.
VM wrappers read one line on stdin with a timeout when invoked with the
single --prepared option. This keeps the receipt out of sudo command arguments.
Transport process arguments can still contain the ephemeral value. Treat
process inspection and system logs as sensitive. The wrapper validates the
format before work and consumes the proof under the existing guest lock.
No arguments still perform a strict refresh.
Use sudo -n -l to check argument permissions. Never probe an unverified wrapper
by invoking it with prepared arguments.

## Site capture rules

Only guests using a non-root account for privileged work need sudo grants.
Grant the exact commands required by the wrapper, even for APT-only updates.
An LXC using `pct exec` already runs as guest root. Archiving the sudo rule
is optional. To include it, add `include = ["/etc/sudoers.d/labctl"]` under
the appropriate capture table only if the transport already has read access.
Do not broaden access just to make a capture succeed.


**Start with no file.** To change what can be copied to the private mirror,
create `/etc/labctl/footprint.toml` on the Proxmox host. List only changes.
Do not copy the release manifest. Keep the file root-owned, preferably mode
0600, with root-owned parents. Neither the file nor its parents may be
symlinks or writable by group or others. Use a regular file with one hard
link at most 64 KiB in size.

Use [`labctl capture`](capture.md) for the full selection.
The [health capture command](health.md#version-control-and-rollback)
only copies health scripts. It respects exclusions before guest contact.
The [discovery component](#guest-file-discovery) uses additional file
selections. They do not cause this command to fetch other files.

To keep checking services on `web` while excluding its script from capture,
use the following file. Replace `web` with a guest in inventory.

```toml
[guests.web.capture]
exclude = ["/usr/local/libexec/labctl/health"]
```

To declare extra file selections, combine site and guest tables.

```toml
[capture]
include = ["/etc/systemd/system/worker.service"]
exclude = ["*.bak", "cache/"]

[guests.web.capture]
include = ["/etc/nginx/sites-available/web"]
exclude = ["*.local"]
```

The web guest inherits the worker file and both site exclusions. It adds
the nginx file and its own exclusion. Other guests get only the site
changes. Duplicate entries count once. Omitted or empty arrays keep all
inherited settings. To undo a rule, remove it where it was declared.

**The first matching level decides.** Check guest rules first, then site
rules, then release defaults. Within one level an exclusion beats an exact
include. Mandatory protections always apply.

For example, the site above excludes `*.bak`. To capture one exception
on `web`, add its exact path to the guest's `include` list. Other backup
files remain excluded. If `web` also excludes `*.bak`, its own exclusion
wins. The same rule lets a site include override a release convenience
exclusion. Omitting a pattern never cancels an inherited exclusion.

Keep secrets outside capture locations. A site exclusion is a preference
that a guest-specific rule in this same host file can override. Guests
cannot set those rules themselves.

- **include** accepts exact absolute guest file paths. Use letters, digits,
  underscores, dots, plus signs, hyphens, `@` and `~` in path components.
  No globs, variable expansion or directory traversal. An include cannot
  add a recursive root or authorize reading credentials.
- **exclude** uses case-sensitive paths. A leading slash anchors a pattern
  at the guest root. Otherwise it can start at any directory. Use `*` and
  `?` within a component and `**` as a whole component for zero or more
  directories. A trailing slash matches descendants. Negation and character
  classes are unsupported.

Invalid rules, unknown guests and unsafe files stop capture before any guest
is contacted. Keep secrets out of the code tree. Filename filters alone
cannot identify sensitive contents. Exclusions leave existing copies intact
and do not affect execution, health checks, required digests or trust checks.

Upgrades and rollback preserve this file. Each supporting release applies
its own defaults. Review new selections after switching releases. Older
releases without site rules ignore exclusions, so check support before
capturing again. Removing the file restores shipped defaults.

### Guest file discovery

Discovery is read-only. Review and maintenance scan the guest code
directory. Explicit capture also checks configured paths elsewhere. It never
executes discovered scripts, changes permissions or writes to a mirror.

For readable files it returns guest-relative paths, permission bits, byte
counts and SHA-256 digests. File contents stay on the guest. An exclusion
from capture can still leave a digest available for integrity review.
Protected names such as `.env` are skipped before hashing. Keep secrets
outside the tree. Names alone cannot identify every secret.

| Result | Meaning |
| --- | --- |
| Absent | The expected path was missing. Check whether that guest needs it. |
| Excluded | A protected name was skipped. No file digest is available. |
| Unsafe | Check ownership, links, file type, parent permissions or command mode. |
| Changed | A file or directory changed during inspection. Retry after edits finish. |
| Inaccessible | Check access as the transport account. Discovery never elevates permissions. |
| Offline or unavailable | The guest was stopped or the transport could not confirm a result. |
| Limit, timeout or invalid | Inspect size, depth and connectivity. No usable scan was returned. |

A scan permits at most 512 visited entries including directories, 512 result
rows, 32 levels, 1 MiB per file and 16 MiB of file data in total. The guest
probe has 30 seconds. Requests are limited to 64 KiB and transport replies
to 512 KiB. An incomplete result cannot establish that the guest is unchanged.
