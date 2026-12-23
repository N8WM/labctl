# Install Labctl

Install the latest stable release on the Proxmox host. For an existing
installation, see [updates and rollback](updates.md) or [uninstall](#uninstall).

## Install with curl

Run as root or with sudo access on a host that meets the [requirements](#requirements).

```sh
curl -fsSL https://raw.githubusercontent.com/N8WM/labctl/main/install.sh | bash
```

This executes the launcher from the project’s `main` branch over HTTPS.
It checks the downloaded Python installer against a digest embedded in
the launcher. That catches mismatched files. You still trust the launcher
itself. For an independent check, use [manual verification](#manual-verification).

The installer verifies the release archive against its repository,
workflow, tag and commit before extraction. Release verification is
mandatory for both curl and `labctl self update`. No GitHub login is
required. See [release verification](updates.md#release-verification).

### Preview or select a version

```sh
curl -fsSL https://raw.githubusercontent.com/N8WM/labctl/main/install.sh | bash -s -- --dry-run
```

To preview a specific version, enter its tag from [Releases](https://github.com/N8WM/labctl/releases).

```sh
read -r -p 'Release tag ' tag &&
  curl -fsSL https://raw.githubusercontent.com/N8WM/labctl/main/install.sh | bash -s -- --tag "$tag" --dry-run
```

Remove `--dry-run` to install the selected version.
Live setup reads confirmation from the controlling terminal. A missing
terminal stops the install. When scripting a preview, enable `set -o pipefail`
in the calling Bash shell so a failed initial download returns an error.

## Requirements

Use a Proxmox VE host with systemd, Python 3.11 or newer with
`tarfile.data_filter`, Git, OpenSSH client tools, Bash, tar, tmux,
diffutils and util-linux. Tests use an isolated network namespace.
For GitHub downloads you also need curl, CA certificates and outbound
HTTPS. A missing or outdated GitHub CLI requires `sqv` or `gpgv` and
`dpkg-deb` for [temporary verification](#github-cli).

## Manual verification

Start in an independently trusted checkout at the reviewed commit. The
commands below compare the download with the committed installer before
running a preview. A digest obtained from the same unverified download
cannot establish trust.

```sh
(
  set -eo pipefail
  revision=$(git rev-parse --verify HEAD)
  digest=$(git show "$revision:bootstrap.py" | sha256sum | cut -d ' ' -f1)
  work=$(mktemp -d)
  trap 'rm -rf -- "$work"' EXIT
  cd "$work"
  curl -fsS --proto '=https' --max-time 60 \
    "https://raw.githubusercontent.com/N8WM/labctl/$revision/bootstrap.py" -o bootstrap.py
  printf '%s  bootstrap.py\n' "$digest" | sha256sum -c -
  /usr/bin/python3 -IB bootstrap.py --repo N8WM/labctl --dry-run
)
```

Review the preview, then repeat the block without `--dry-run` to install.
The installer still verifies the release archive separately.

## Permissions and confirmation

Review the target version, release notes and any proposed setup or dependency
changes before confirming. A local checkout shows the source commit instead.
At the `[y/N]` prompt, press Enter to decline. Live installs require a terminal.

Add `-v` or `--verbose` for verification details, paths, revisions and test
counts when available. For example, preview a local build with
`./install.sh --init --dry-run -v` or a published release with

```sh
curl -fsSL https://raw.githubusercontent.com/N8WM/labctl/main/install.sh | bash -s -- --dry-run --verbose
```

- **Regular administrator.** Preparation runs with your permissions. After
  approval the installer invokes sudo once. Sudo handles authentication
  on the terminal according to local policy. The installer never reads
  your password. Use an account with full administrative access. Do not
  grant passwordless access to a Python interpreter for this purpose.
- **Root shell.** No sudo dependency or second elevation step. This path
  runs preparation as root too, so verify the bootstrap first.
- **Dry run.** No elevation, package changes, service changes or activation.
  A regular user verifies and inspects the package. Root additionally
  runs isolated tests, validates host state and previews missing files.

The privileged process receives a snapshot of the installer and package
bytes over standard input. It checks transfer digests and uses a new
private directory. For published releases it checks the tag, commit and
provenance again before extracting its own copy. It never runs the caller’s
extracted files. Transfer checksums detect changes during handoff.
The standard launcher trusts the project branch. Manual verification lets you check the bootstrap independently. A local
build instead trusts the reviewed checkout and its commit.

Use a root shell for normal host maintenance and rollback.

## Local checkout

Use a trusted, clean checkout on the host. The installer packages the
committed revision locally. Review the checkout before granting privileges.

```sh
./install.sh --init --dry-run
./install.sh --init
```

For an existing installation, omit `--init`. Local setup uses no release
downloads. Add `--with-gh` for [GitHub CLI setup](#github-cli).

## Host files

Configure mail delivery to local root separately. Initialization adds
the following files only when missing.

| Path | Initial content |
| --- | --- |
| `/etc/labctl/inventory.toml` | One disabled example guest. Replace it with reviewed entries. |
| `/usr/local/bin/health` | Read-only package audit and management unit checks |
| `/etc/systemd/system/homelab-postboot.service` | Startup checks through the current release |
| `/etc/systemd/system/homelab-postboot.timer` | Enabled for future boots, never started during setup |

Review an existing health command before initialization. Labctl runs it as
root. Initialization preserves existing configuration and checks for
conflicting units. It leaves existing timer enablement unchanged. It does
not configure guest accounts, wrappers, sudo, SMTP, aliases or Git remotes.
Keep site inventory and guest captures private. Initialize a separate Git
repository for [guest capture](capture.md#set-up-the-mirror).

Root dry runs stage, test and validate without activation. Tests run as an
unprivileged account with networking isolated. Activation uses the maintenance
lock and rejects active managed sessions or busy startup checks. Releases live
in per-commit directories under `/opt/labctl/releases/`. An atomic current link exposes the CLI at
`/usr/local/bin/labctl`. The previous link retains the prior revision.
Reinstalling identical files preserves the rollback target. Deployment leaves
guest scripts, logs and site settings independent of release changes.

The guest layout in `updater/footprint.toml` belongs to each release.
Switching or rolling back releases switches the layout with the code.
[Coordinate guest migrations](configuration.md#migrate-guest-scripts)
when paths change. Uninstall removes the manifest with its verified
release and leaves guest files and sudo grants untouched.

## GitHub CLI

Published installs and self-updates use the system GitHub CLI when it
supports attestation checks. Otherwise Labctl downloads a temporary
verifier. It checks the pinned GitHub CLI keyring, authenticates the
Debian index with `sqv` or `gpgv`, verifies the package checksum and
extracts it with `dpkg-deb`. Temporary storage must allow execution.
Verification failures stop setup. This step leaves APT state untouched.

When a temporary verifier is necessary, the live plan includes permanent
GitHub CLI setup through APT after approval and validation.
For a local checkout the same setup is optional. Run these
commands from a reviewed checkout. Include `--init` on a new host.

```sh
./install.sh --with-gh --dry-run
./install.sh --with-gh
gh --version
apt-cache policy gh
```

This installs the checked-out Labctl revision as well as GitHub CLI.
A local checkout dry run previews APT setup without downloads. The live setup needs HTTPS access, CA certificates and APT.
It verifies the SHA-256 digest of the [official keyring](https://github.com/cli/cli/blob/trunk/docs/install_linux.md)
before writing any APT files. If the digest changes, review the upstream
key rotation and the installer pin before retrying.

| Managed path | Purpose |
| --- | --- |
| `/etc/apt/keyrings/githubcli-archive-keyring.gpg` | Signing keys scoped to the GitHub CLI source |
| `/etc/apt/sources.list.d/github-cli.list` | Official stable repository for the host architecture |
| `/etc/apt/preferences.d/labctl-github-cli` | Allow `gh` and exclude other packages from that origin |

Setup refreshes only this source and requests only `gh`. It stops on
conflicting local configuration. Repeat setup skips APT when the files
match and the installed CLI supports the verification options. Routine
host APT upgrades keep `gh` current. No login, token or guest setup is
required. Labctl rollback leaves installed packages and APT settings in
place. A failure during APT setup removes only newly created configuration
files. Inspect `dpkg --audit` if package installation was interrupted.

## Scheduled monitoring

`labctl monitor enable` installs `labctl-monitor.timer` and
`labctl-monitor.service` under `/etc/systemd/system/` and enables the
timer through `timers.target.wants/`. The service runs the current release.
[Scheduled checks](health.md#scheduled-checks) store the last check time, duration
and unresolved incidents in `/var/lib/labctl-monitor.json` (mode 0600).
This is generated state. Editing it prevents further checks until reviewed.
No guest files, mail configuration or packages are added.

`labctl monitor disable` removes the enablement link and stops scheduling.
It preserves both units and state. Upgrading keeps the existing setting.
Disable before rolling back to a version without monitoring. The service
skips runs when its executable is absent. Use a monitoring-aware version
for removal. A clean reinstall starts with monitoring off.

## Uninstall

Run as root on the host. Start with the read-only preview.

```sh
labctl self uninstall --dry-run
```

Review the paths, then run `labctl self uninstall` in a terminal. Press
Enter to cancel or type `y` to confirm. Labctl checks again before removal.
If a session, maintenance lock or startup check is busy, wait until it
finishes and repeat the preview. Labctl never stops a running check.

The command removes the standard CLI and release links, verified releases,
and unchanged host files created by the installer. It stops and disables
the managed startup timer. It also stops the managed monitoring timer,
checks again for active work and removes verified monitoring units, their
enablement link and generated state. Unverified monitoring files stay in
place and appear in the receipt. Active customized units require review. A short receipt lists retained locations.
No guest is contacted. Guest scripts under `/usr/local/libexec/labctl/`,
legacy copies and guest sudo rules stay in place. Shared packages, APT settings and source checkouts
stay in place.

| Retained location, when present | Contents |
| --- | --- |
| `/etc/labctl` | Inventory, guest captures and local Git history |
| `/etc/labctl/config.toml` | Optional [concurrency settings](configuration.md#concurrency) |
| `/etc/labctl/footprint.toml` | Optional [site capture rules](capture.md#site-capture-rules) |
| `/var/log/homelab-updater` | Maintenance logs and boot reports |
| `/var/cache/labctl` | Release check cache |
| `/usr/local/bin/health` | Pre-existing or edited host health script |
| `/opt/labctl/releases` | Modified or untracked releases |

**Older installations.** Versions through v1.0.1 did not record file ownership.
New installers keep a local record in `/opt/labctl/.managed-v1.json`. They
do not claim existing files on upgrade. A changed or unverified release
directory is preserved as a whole.

If the preview flags older or customized startup units, review
`systemctl cat homelab-postboot.timer homelab-postboot.service`. Check for
other consumers before disabling an old timer. Unmanaged startup files stay
on disk. Resolve unexpected links or overrides before retrying. If removal
is interrupted and the command is missing, use `./bin/labctl self uninstall --dry-run`
from a trusted checkout that supports uninstall. Reinstall using the same
[installation steps](#install-with-curl) to reuse the preserved inventory.

## Next steps

Run `labctl self version` to check the installed revision.
[Configure the inventory and enroll one guest](configuration.md).
The example remains disabled until you configure it.
