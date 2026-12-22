# Labctl

Labctl runs maintenance on a Proxmox VE host, LXC containers and Linux VMs.
Preview package changes, approve a batch and check service health from one
terminal. Guests keep their own update scripts. You can reconnect to a
running session if your connection drops.

## Install

Run this on the Proxmox host as root or as an administrator with sudo access.

```sh
curl -fsSL https://raw.githubusercontent.com/N8WM/labctl/main/install.sh | bash
```

For a local checkout, a specific version or optional manual verification,
see the [installation guide](docs/install.md). To remove Labctl while
keeping your site data, see [Uninstall](docs/install.md#uninstall).

## Setup

Edit `/etc/labctl/inventory.toml` as root. Replace the disabled example
with a guest’s Proxmox name, ID and connection method. Install
`/usr/local/libexec/labctl/update` inside the guest before enabling it.
Add `preflight` for maintenance prerequisites and `health` for service checks.
See [guest setup](docs/configuration.md) for LXC, SSH and QGA examples
or jump to the [inventory fields](docs/configuration.md#inventory-fields).

## Run

Run maintenance as root on the Proxmox host. Replace `web` with your guest’s
name. The first two commands inspect it. The third starts an interactive update.

```sh
labctl plan web --packages
labctl health web
labctl update web
```

**`labctl update` without a target selects the host and all eligible guests.**
Use `labctl update host` or `labctl update guests` to limit the scope.
Reboots require separate confirmation.

| Task | Command |
| --- | --- |
| Preview all targets | `labctl plan` |
| [Check maintenance readiness](docs/health.md#preflights) | `labctl preflight` |
| [Check pending reboots and packages](docs/reports.md#pending-maintenance) | `labctl pending` |
| Rejoin a maintenance session | `labctl attach` |
| [Review guest files](docs/configuration.md#review-guest-files) | `labctl review web` |
| [Capture guest files](docs/capture.md) | `labctl capture --dry-run` |
| [Scheduled health checks](docs/health.md#scheduled-checks) | `labctl monitor status` |
| [Review results](docs/reports.md#run-history) | `labctl history` |

Run `labctl` for help. See the [operator guide](docs/usage.md),
[troubleshooting](docs/troubleshooting.md) or [updating Labctl](docs/updates.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development and testing.
[GitHub Issues](https://github.com/N8WM/labctl/issues) tracks the public backlog.

## License

[GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`).
