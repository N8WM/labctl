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
