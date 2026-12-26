# Test changes

Use a disposable Linux machine with the [required tools](../install.md#requirements),
Git, `sudo` or a root shell, and permission to create network namespaces.
Run commands from a trusted checkout. The harness starts with privileges,
so review changes before testing and keep untrusted branches off production hosts.

## Run the suite

```sh
sudo ./tests/run --portable
```

In a root shell, omit `sudo`. The harness copies files to a temporary
directory, uses fixture inventory and runs each Python suite as `nobody`
in a network namespace. It stops on failure. Check the first failing
suite and repeat the full command after fixing it.

| Change | Check |
| --- | --- |
| Guest file review | Test all routes, independent inventory evidence and the dispatch guard in `tests/discovery.py`. Exercise cancellation and preview ordering in `tests/single.py` and `tests/batch.py`. |
| Manual capture | Exercise review, migration, Git conflicts and interrupted transfers in `tests/discovery.py` with private temporary repositories. |
| File discovery | Run the guest probe against temporary trees and simulated LXC, SSH and QGA transports in `tests/discovery.py`. Exercise unsafe files, changes, limits and incomplete replies. |
| Site capture rules | Exercise inheritance, unsafe files and exclusions in `tests/capture_policy.py` and retained site files in `tests/uninstall.py` |
| Guest footprint | Check schema errors, alternate layouts and standalone helpers in `tests/footprint.py`, and archive contents in `tests/releases.py` |
| Planning and inventory | Disabled, stopped, mismatched and unavailable targets in `tests/planning.py` |
| Preparation and execution | Use a simulated clock to separate per-target preview time from rendering and approval in `tests/batch.py`. Check invalid receipts, uncertain completion and no double dispatch in `tests/preparation.py`, `tests/adapters.py` and `tests/execution.py` |
| Output and results | Check file and pipe output in `tests/cli_output.py` and single dispatch across detach and reattach in `tests/sessions.py`. Also check narrow terminals, historical records and missing evidence. |
| Installation and updates | Confirmation, permissions, attestation failures, activation and rollback in `tests/install.py` and `tests/releases.py` |
| Documentation | Resolve relative links and fragments, parse examples and check that packaged files include linked guides |

Do not run an update to test a parser or display change. Use fixtures for
package operations, reboots and email. An unverified outcome must remain
unverified when the transport fails.

After editing `bootstrap.py`, run `sha256sum bootstrap.py` and update
`digest` in `install.sh` in the same change. The portable tests exercise
the piped launcher with the actual bootstrap. A stale digest fails CI.

## Test the packaged tree

The [portable build](releases.md#portable-build) packages the committed
revision twice, compares the archives and tests an extracted copy.
Use it after committing. The working tree must be clean.

For live installer changes, use a disposable Proxmox host. Check root
and regular administrator setup, cancellation, repeat installation,
configuration preservation and [rollback](../updates.md#roll-back).
Verify the previous revision before approving any switch.

## Installer validation

The installer currently runs the full suite before checking the staged
command against the host. Rollback checks the previous command against
the current site configuration without running the suite.

For [#86](https://github.com/N8WM/labctl/issues/86), the proposed split
keeps failures that depend on the deployment visible on the host.

| Where | What to verify |
| --- | --- |
| CI and release workflow | Rebuild twice, compare archives and run every suite on the extracted package before attestation. Keep terminal timing and simulated fleet behavior here. |
| Bootstrap | Verify release identity, provenance and archive safety before loading installer code. Keep privileged verification after elevation. |
| Staged command | Check dependencies and revision. Load site settings and inventory or validate the disabled example on first install. Exercise status, boot history and recovery imports through the existing validation path. |
| Activation and rollback | Retain locking, idle and ownership checks. Verify the public command and systemd target, repeat validation after switching and restore prior links on failure. |

Only skip the suite when the privileged bootstrap explicitly identifies a
verified upstream release. Local builds and releases from other repositories
still need the suite. Older callers must default to full testing. Both local
and downloaded builds pass a `verified` tuple to the installer, so its
presence alone cannot distinguish them.

Before changing the default, compare repeated root dry runs on the same
disposable host with identical inputs. Time the suite and host checks
separately. Cover older bootstraps, sudo elevation, invalid configuration,
a bad revision and failed activation. Confirm failures identify the step
and leave the previous command usable. Keep the unprivileged preview
free of host changes.

## Test footprint changes

Use temporary paths and simulated services, following `tests/install.py` and
`tests/uninstall.py`. Exercise the operation that creates the artifact,
including first use or opt-in setup. Compare the files and enabled units
before and after the operation.

1. Verify a dry run and cancellation leave files and service state unchanged.
2. Check that removal matches the preview. Confirm retained paths appear
   in the receipt without printing file contents or secrets.
3. Cover missing ownership records, replaced files and busy services.
   Preserve unknown items and stop if removal would break active services.
4. Check that repeated removal is safe and reinstall reuses site data.
   For scheduled jobs, test disabling and re-enabling independently of removal.
