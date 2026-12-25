# Update or roll back Labctl

These commands manage Labctl itself. For host and guest maintenance, see
[Run maintenance](usage.md). Run as root on the Proxmox host.

## Check for an update

```sh
labctl self version
labctl self check
```

When the selected tag and commit match the installed release, both
`labctl self update` and `labctl self update --dry-run` report `Up to date`
and exit successfully without downloading assets or changing the rollback target.

## Preview and install

If guests still use `/usr/local/bin/update`, follow the
[guest migration procedure](configuration.md#migrate-guest-scripts)
before activating this layout. Self-update and rollback only change the host.

**Upgrading from v1.2.x?** Guest batches now run up to two upgrades at
once. Check for shared backup locations, storage, and dependencies such
as DNS or VPN access. To keep the previous order while reviewing your
inventory, set `updates = 1` under `[concurrency]` in `/etc/labctl/config.toml`.
Use [update order](configuration.md#update-order) for known prerequisites
after upgrading. Check [preparation limits](configuration.md#concurrency)
separately if APT refreshes also need to run alone.

Run `labctl self update --dry-run` to verify the release and test it without
activation. Review the version change and release notes, then run `labctl self update` and
confirm. Finish any active maintenance session before switching releases.
Check `labctl self version` and `labctl health` afterward.

Use `labctl self update --dry-run -v` to see the exact revision, verifier
output, paths and test counts. The same checks run in concise mode.
Verification failures stop the update and show diagnostic information
automatically. Press Enter at `[y/N]` to decline.

The installed version handles the download and confirmation. When upgrading
from an older version, you may see its original output until the next run.

## Roll back

Save your current settings first. Older releases cannot read `[guest.files]`.
Restore the previous inventory and corresponding guest scripts and sudo
rules before validating a rollback across the layout change.

Run `labctl self rollback --dry-run` and verify the displayed target. If it
is the revision you want, run `labctl self rollback` and confirm. This needs
a previous local installation. A fresh install has no rollback target.
Add `--verbose` to see the exact target path. Verify the active revision afterward.

Local development installs may have only a commit revision. The equivalent source
command is `./install.sh --rollback`. Keep it available if rolling back to
an older CLI without self commands. Rollback changes code only. Preserve
compatible site settings separately. No self command performs package
maintenance or reboots a guest.

For complete removal, see [Uninstall](install.md#uninstall).

## Release verification

The default source is the upstream public GitHub repository. Without
`--tag`, self-update follows GitHub's designated latest published release.
Only stable `vMAJOR.MINOR.PATCH` versions qualify. Drafts, prereleases,
unpublished tags and missing assets stop the run. A custom `--repo` changes
which repository and workflow can authorize code execution as root for
this invocation. Choose only a trusted project, even for a dry run.

The updater resolves the tag to its commit, including annotated tags.
It downloads the versioned tar archive and the matching `.tar.gz.json` bundle
into a private temporary directory. It runs `gh attestation verify` with
the bundle, expected repository, `.github/workflows/release.yml`, source
ref, commit and GitHub-hosted runner requirement. No GitHub login is
needed. HTTPS access to GitHub and the verifier's trust data is required.
Verification failure stops the update before extraction. There is no
automatic retry using SSH signatures or unsigned checksums.

After verification Labctl checks the tag again, rejects unsafe archive
entries and checks VERSION. The privileged installer stages the verified
source directly and runs the same isolated tests and validation used for
local builds. A root dry run ends here. Review the target and run
`labctl self update` to activate. To pin a version, pass `--tag` with
the same release tag to both commands. The
live command verifies the download again and checks the active release
under the maintenance lock before switching.

Stable installs reject lower versions and changes to the commit for the
currently installed version.

## Update notices

On versioned installations, interactive root commands read a local cache
for the default upstream. The first command with missing or stale metadata
starts a detached lookup. The command checks the cache again after its
output. A result that arrives later can appear on the next invocation.
The command never waits for the lookup. Successful checks expire after
24 hours. An unsuccessful attempt preserves the last result and delays
automatic retries for one hour. The lookup has a five-second deadline
including DNS. No scheduled service is required.

A newer stable release gets a footer with `labctl self update` at most
once per 24 hours per host. A new version can appear immediately.
`labctl self check` requests fresh metadata even during the cooldown and
reports errors directly. If another lookup holds the lock, retry after
it finishes. Seeing an update through an interactive manual check also
suppresses a duplicate automatic reminder. An unversioned development
build can check explicitly, but cannot determine whether it is behind.

Running `labctl` with no arguments, requesting help at any level and using
either `labctl version` or `labctl self version` all qualify. If the first
`labctl version` finishes before discovery, the next interactive command
can display the notice.

Automatic checks skip `self check`, `self update`, `self rollback` and
`self uninstall`. They also skip noninteractive sessions, managed workers,
JSON output, pipes and redirects. Set `LABCTL_NO_UPDATE_CHECK=1`
to suppress them entirely. The local inventory and maintenance checks
remain independent of release discovery. No guest or host inventory
is sent to GitHub.

The host stores metadata, notification times and nonblocking locks in
`/var/cache/labctl/`. Checks require only public release metadata from
GitHub. They never fetch release assets or authorize an installation.
Self-update verifies the release independently of the cache.
