# Labctl

Labctl runs maintenance on a Proxmox VE host, LXC containers and Linux VMs.
It previews package changes, runs each guest’s update script and checks
service health afterward.

## Install

Run this on the Proxmox host as root or as an administrator with sudo access.

```sh
curl -fsSL https://raw.githubusercontent.com/N8WM/labctl/main/install.sh | bash
```

For a local checkout, a specific version or optional manual verification,
see the [installation guide](docs/install.md).

## Setup

Edit `/etc/labctl/inventory.toml` as root. Replace the disabled example
with a guest’s Proxmox name, ID and connection method. Install
`/usr/local/bin/update` inside the guest before enabling it.
See [guest setup](docs/install.md#guest-setup) for an example.

## Run

Start with one guest. Replace `web` with its inventory name.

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
| Check pending reboots and packages | `labctl pending` |
| Rejoin a maintenance session | `labctl attach` |
| Review results | `labctl history` |

Run `labctl` for help. See [maintenance](docs/PREVIEW.md),
[health checks](docs/BOOT.md#guest-health) and [updating Labctl](docs/RELEASES.md#managing-labctl-itself).

## License

[GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`).
