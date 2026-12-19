# Troubleshooting

Start with the [session](#lost-connection-or-quiet-dashboard) and the
[recorded outcome](reports.md#run-history). Avoid repeating a command while
a remote job might still be running.

## Lost connection or quiet dashboard

1. Run `labctl status`. If a managed session exists, run `labctl attach`.
   For a run started inside your own tmux session, reconnect to that session.
2. An update spinner pauses when output stops. A quiet package manager can
   still be working. Check `labctl history web` and the target’s private
   output log. Replace `web` with the affected guest.
3. If completion is unknown, check the guest directly. A disconnected SSH
   client or lost guest-agent response cannot establish whether the job ran.
   Verify the outcome before considering another attempt.

## Target skipped or blocked

Compare `labctl list` with `labctl plan`. Check the inventory name, VMID,
transport and owning node. Disabled and stopped guests are skipped. For a
blocked guest, check Proxmox locks, template status and access before running
`labctl health web -v`. See [guest setup](configuration.md#verify-access).

## Package estimate missing or changed

A missing estimate is different from zero upgrades. Check the target’s
APT indexes, `python3-apt` availability and package manager errors. If a
plan changed, inspect the cause and request a new preview. A queued
application update can still run with zero package upgrades.
See [package previews](usage.md#cached-package-simulation).

## Health or startup failure

Use `labctl health web -v` to identify failed services. A basic result
confirms access but provides no service receipt. Review the
[health script](health.md#guest-health) and check the service locally.
For a host restart, compare `labctl history --boots --json` with
`journalctl -u homelab-postboot.service -b`. Check whether a new boot was
observed before diagnosing service readiness. See [recovery](recovery.md).

## Installer or release verification failure

Check [requirements](install.md#requirements), the selected tag, HTTPS
access and the reported verification failure. Keep the provenance checks
enabled. If the maintenance lock is busy, let the current job finish.
Use [rollback](updates.md#roll-back) only after checking the previous
revision. Rolling back Labctl does not undo host or guest package changes.

## Reporting a problem

Include the Labctl version, command, exit status and a minimal sanitized
example in [GitHub Issues](https://github.com/N8WM/labctl/issues).
Keep raw logs, addresses, inventory and credentials private.
