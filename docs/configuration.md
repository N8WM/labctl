# Configure the inventory

Edit `/etc/labctl/inventory.toml` as root on the Proxmox host. The host is
implicit. Add one `[[guest]]` table per container or VM in the order you
want guests updated. Keep at least one entry. A disabled example is enough
for host-only maintenance.

## Choose a transport

These examples start disabled. Use the exact Proxmox name and numeric ID.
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

Run `labctl list` to check the file, then [prepare guest access](guest-setup.md)
before enabling an entry. Keep private inventory and mirrors outside the
Labctl source tree.

## Describe planned work

Optionally add `actions = ["APT upgrade and cleanup", "Refresh application"]`
and `impact = "Dashboard"` to the guest entry before any check_files table.
These are descriptive labels only. Review them when changing the wrapper.
Omit unknown actions. A newly enrolled guest still works without these labels.
Never include shell commands, credentials or private configuration.

## Optional checks and fresh previews

Optional deeper checks require reviewing the installed wrapper's check-only
path, including any helper it calls. Add `[guest.check_files]` immediately under
the entry with update set to its lowercase SHA-256 and any additional reviewed
helper basenames mapped to their digests under /usr/local/bin.
Before invoking --check-only, the probe compares those
digests on the guest. A change requires review before refreshing the digest.
Remove the optional table to return to basic checks. Do not edit a wrapper
while checking it. The digest guard assumes a trusted guest.

Use `prepare_sha256` only after [enrolling a compatible wrapper](guest-setup.md#guest-apt-preparation).
If both digests are present, `prepare_sha256` must equal `check_files.update`.
Place all guest-level settings before the `[guest.check_files]` table.

## Configure reboot order

Guest [health scripts](health.md#guest-health) are automatically discovered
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

See [reboot review](recovery.md#optional-reboot-review) for the checks before and after restart.
