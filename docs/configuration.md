# Guest setup and inventory

The inventory tells Labctl which guests to manage, how to reach them and
in what order to update them. Each guest supplies its own update script.
The Proxmox host is always implicit.

[Concurrency](#concurrency) controls how much work can run at once.
[Update order](#update-order) keeps dependent upgrades apart.

## Choose a transport

As root on the host, edit `/etc/labctl/inventory.toml`. Copy **one** entry
per guest and match its Proxmox name and ID. For host-only maintenance,
keep the disabled example. An empty inventory is invalid.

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

Run `labctl list` to validate the file. [Prepare the guest](#prepare-the-guest)
before enabling it. Moving from the old layout? [Migrate guest scripts](#migrate-guest-scripts) first.

To change an existing VM, see [Switch between SSH and QGA](#switch-between-ssh-and-qga).

## Inventory fields

Put all settings for one `[[guest]]` before its optional `[guest.files]`
table. Start the next guest with a new `[[guest]]`.

| Field | Required or default | Value |
| --- | --- | --- |
| `name` | Required | Unique Proxmox name matching `[a-z][a-z0-9_-]*`. Reserved names are `host`, `guests`, `sync` and `add`. |
| `id` | Required | Unique integer from 100 to 999999999 |
| `transport` | Required | `"lxc"`, `"qga"` or `"ssh"` |
| `user` | VMs only, required | Guest account for QGA or SSH |
| `address` | SSH only, required | Unique IPv4 address |
| `enabled` | `true` | Set to `false` to skip a running guest. Maintenance skips stopped guests. |
| `actions` | `[]` | Up to 20 display labels of 1–160 printable characters each, e.g. `["Upgrade packages", "Refresh containers"]` |
| `impact` | `""` | Printable description of a possible interruption, e.g. `"Web service may restart"` |
| `integrity` | `"warn"` | Untracked code defaults confirmation to no. `"strict"` blocks it. |
| `fresh_preview` | `false` | Use cached APT estimates unless you [enroll the wrapper and helpers](guest-apt.md). |
| `reboot` | Omitted | Opt in with `"serial"` or `"parallel"`. [Health checks are required](#configure-reboot-order). |
| `update_after` | `[]` | [Update prerequisites](#update-order) among eligible guests in the batch |
| `reboot_after` | `[]` | Guest names to wait for when also selected, e.g. `["storage"]` |
| `[guest.files]` | Empty | Quoted paths relative to `/usr/local/libexec/labctl/` mapped to 64 lowercase hexadecimal SHA-256 digits. [Generate the table](#review-guest-files). |

`actions` and `impact` describe the plan. They never run commands. Keep
credentials out of these fields and inventory files out of the source tree.

## Prepare the guest

Install the guest scripts in `/usr/local/libexec/labctl/`. Start with
`update` alone. No guest manifest or inventory switch is needed.

| File | When Labctl uses it |
| --- | --- |
| `update` | After approval and successful preflight. Running it directly performs maintenance. |
| [`preflight`](#standalone-preflight) | Optional read-only prerequisites for a guest update |
| [`health`](health.md#guest-health) | Optional service checks, independent of maintenance |
| `lib/` | Private helpers, including the two files for [fresh APT previews](#guest-apt-preparation) |

Review the guest’s backup and recovery procedure. The `update` script
must run unattended without arguments, return nonzero on failure and keep
secrets out of logs. Calling it directly can change the guest.

Use guest root ownership and [check permissions](#check-existing-guest-permissions).
LXC commands already run as guest root. For non-root VM accounts, grant
noninteractive sudo only for the exact privileged commands required, even
for APT alone. Recording a [copy of sudoers](capture.md#site-capture-rules)
is optional.

Labctl reads the [layout](../updater/footprint.toml) from its host release.
Other scripts such as `backup` run only if your scripts call them. Uninstall
leaves guest files and access rules in place.

## Verify access

Set `enabled = true` when ready. Substitute your guest’s name for `web`.

```sh
labctl list
labctl plan web
labctl review web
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

## Switch between SSH and QGA

Change one VM at a time while maintenance is idle. QGA uses the Proxmox
guest agent and works without a network login. Keep a working console
or SSH session available until you have verified the change.

For example, replace this SSH entry in `/etc/labctl/inventory.toml`

```toml
[[guest]]
name = "builder"
id = 901
transport = "ssh"
user = "operator"
address = "192.0.2.1"
enabled = true
```

with this QGA entry, or reverse the change to use SSH.

```toml
[[guest]]
name = "builder"
id = 901
transport = "qga"
user = "operator"
enabled = true
```

1. **Before editing**, save the original entry including its file pins,
   dependencies and other options. Preserve those fields. Match the VM ID
   and guest identity against the Proxmox console. Check the account and
   [script permissions](#check-existing-guest-permissions) on both paths.
   QGA still runs privileged scripts through the configured user and
   noninteractive sudo. Keep grants limited to the exact commands.
2. **Check the destination from the host.** For QGA, enable the agent in
   Proxmox and ensure it is running inside the VM. Check that the ping
   succeeds, guest execution reports exit code zero and the help includes
   `--expand-environment`.

   ```sh
   qm agent 901 ping
   qm guest exec 901 -- /usr/bin/id -un
   qm guest exec 901 -- /usr/bin/systemd-run --help
   ```

   For SSH, compare the host key fingerprint with the VM console before
   trusting it. Test access independently, including before switching back.

   ```sh
   ssh -nT -o BatchMode=yes -o StrictHostKeyChecking=yes operator@192.0.2.1 id -un
   ```

3. **Edit and verify.** Run `labctl list`, `labctl plan builder` and
   `labctl review builder`. Resolve unexpected changes before continuing.
   If the guest hooks are read-only, also run `labctl preflight builder`
   and `labctl health builder -v`.
4. **At the next attended maintenance window**, run `labctl update builder`.
   Check the dashboard and watch the [private run log](reports.md#run-history)
   for output as the wrapper emits it. For QGA, note the
   `Observing guest-update-….service` line. After completion check the
   transport and exit code in `labctl history builder --json`.

If validation fails before dispatch, restore the saved entry and repeat
the access checks. If a connection drops after dispatch, inspect the
original run first. For QGA, check the recorded unit with `systemctl status`
and `journalctl -u` inside the VM. A missing unit alone cannot establish
completion. Confirm the original job has ended and inspect its result
before retrying. Labctl never switches transports automatically.

## Review guest files

Run `labctl review web` on the host. This read-only command lists findings
and prints a proposed `[guest.files]` table for the entire code tree.
It needs no Git repository. An offline or incomplete scan cannot produce
a usable baseline.

Before package preparation, Labctl checks every eligible guest's code
directory against the host inventory. This includes private helpers,
preflight and health scripts. Capture exclusions cannot hide code from
review. [Discovery limits and protected names](capture.md#guest-file-discovery)
apply. Keep secrets, caches and unrelated files outside this directory.
Configuration captures elsewhere are outside this comparison.

| Finding | What to do |
| --- | --- |
| Changed | Inspect the modification. Restore the file or revise the reviewed digest. |
| Missing | Check the installation and whether the file was intentionally retired. |
| Untracked | Check the file before trusting it. This refers to inventory coverage, irrespective of Git status. |
| Unverifiable | Check guest identity, access, ownership, permissions and discovery limits. |

Changed, missing or unverifiable required files block the whole preview.
Strict mode also blocks new files until reviewed. Changing capture
exclusions cannot silence a maintenance finding.

To record a baseline, compare the files with trusted copies and verify
the proposed digests independently with `sha256sum`. A compromised guest
can misreport its contents. Save the inventory, then paste the reviewed
table below that guest’s settings. Run `labctl review web` again.
Neither updates nor [capture](capture.md) write this table.

To require full coverage, set `integrity = "strict"` above the table.
For `fresh_preview = true`, review `update`, `lib/guest_prepare.py` and
`lib/apt_probe.py` before [enrollment](guest-apt.md). Helpers run before approval.

## Concurrency

Labctl can update two guests at once by default. If guests share slow
storage, bandwidth or a service that cannot tolerate concurrent maintenance,
lower the limit. Before your first parallel run, check whether any wrappers
rely on inventory order or write to the same backup location.

Create `/etc/labctl/config.toml` only to override a default. For example,
set just `updates = 1` under `[concurrency]` to run upgrades one at a time.
The complete defaults are

```toml
[concurrency]
updates = 2
preparation = 4
health = 4
reboots = 2
```

Each value is an integer from 1 to 16. Omitted keys retain their defaults.
Changes take effect on the next invocation. Unknown keys and invalid
values are rejected. Run `labctl list` to check the settings and inventory
without contacting guests. A broken link to a missing file is an error.
The installer never generates this file. Uninstall
and rollback leave it in place.

- `updates` limits guest jobs from preflight through final observations.
  The Proxmox host always runs alone before guest updates.
- `preparation` limits guest file review and package previews, including
  fresh APT refreshes. Set this to 1 too if refreshes need to run alone.
- `health` limits health, startup recovery and standalone preflight probes.
  Lower limits leave less time for retries within the recovery deadline.
- `reboots` caps groups of guests explicitly configured for parallel
  reboot. Serial guests still reboot alone.

## Update order

To update `storage` before `web` when both are eligible, add this line to
the `web` entry in `inventory.toml`, above any `[guest.files]` table.

```toml
update_after = ["storage"]
```

Labctl only waits for prerequisites approved in the same batch. It never
adds or starts another guest. A failed prerequisite blocks its dependents,
including indirect ones. Other ready guests can continue. Unknown names,
duplicates and cycles are rejected.

The prerequisite must finish its update successfully. This does not wait
for post-update health or reboot recovery. Preparation can still overlap.
[Reboot order](#configure-reboot-order) is independent. If rolling back
to a release without `update_after`, restore a compatible inventory first.

## Configure reboot order

A guest needs a working [health script](health.md#guest-health) and
explicit reboot settings to join [reboot review](recovery.md#optional-reboot-review).
Use `"serial"` to reboot alone or `"parallel"` for groups of up to two by default.
See [concurrency](#concurrency) to change that limit.
For example, add these settings to `web` if it depends on `storage`.

```toml
reboot = "serial"
reboot_after = ["storage"]
```

This dependency example applies only when both guests are selected. It never
adds a guest, changes update order or changes Proxmox startup settings.
A failed prerequisite defers its selected dependents. Unrelated guests
continue after their own checks. Unknown inventory names and cycles are
rejected. Loss of shared Proxmox inventory, history write failures and
cancellation prevent new groups from starting.

## Standalone preflight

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
script or `basic` when it is absent. [Pin the script](#review-guest-files)
if its absence must block an update.

## Check existing guest permissions

Inspect each guest with `namei -l /usr/local/libexec/labctl/update`.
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
  files in the code tree. Keep sudo grants restricted to the exact commands.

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

## Guest APT preparation

By default the wrapper refreshes APT after confirmation. To refresh before
confirmation and reuse the result once, follow [Fresh APT previews](guest-apt.md).

## Migrate guest scripts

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
   update the receipt consumer using [the enrollment steps](guest-apt.md#enrollment-and-rollback).
3. Check syntax, file permissions and dependencies. Prepare the new
   [inventory](#enroll-or-migrate-an-inventory) separately. Recompute the `[guest.files]` digests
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

### Enroll or migrate an inventory

For new guests, [review the guest files](#review-guest-files). When converting
an existing entry, save a copy and change one guest at a time.

Existing `check_files` and `prepare_sha256` settings load without rewriting
the inventory. When converting a guest, move all digests into `files`,
use `update` for the wrapper digest and replace `prepare_sha256` with
`fresh_preview = true`. For a previous `reviewed_files` table, also set
`integrity = "strict"` to preserve its coverage. Replace all old settings
for one guest together. Mixing formats within an entry is rejected.

For rollback, restore matching scripts, grants and the saved compatible
inventory before validating the previous release. Uninstall retains the
inventory and private [captures](capture.md).
