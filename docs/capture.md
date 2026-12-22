# Capture guest files

Use a root shell on the host. The guest is authoritative. Capture copies
files into a private Git working tree for review. It never executes them,
deploys them, updates inventory pins or approves a baseline. Updates and
health checks leave the mirror alone. Use [guest file review](configuration.md#review-guest-files)
for maintenance checks, including on sites without Git.

## Set up the mirror

Use a root-owned directory without symlinks or group or other write access.
If you already track `/etc/labctl` in Git, create just the guests directory.
Otherwise initialize a private repository there once.

```sh
install -d -m 0700 /etc/labctl/guests
git -C /etc/labctl/guests init
```

Keep the repository private. Move secrets outside the selected paths before
capture. Review the [capture rules](configuration.md#site-capture-rules)
for site exclusions and the [discovery limits](configuration.md#guest-file-discovery).
Protected names are skipped. Binary data, invalid UTF-8 and common credential
patterns can block a transfer. These checks cannot identify every secret.
Sudoers files require an [explicit include](configuration.md#site-capture-rules).
Excluded configuration outside the code directory is skipped before access.

## Migrate flat copies

Skip this step on a new installation. With a clean working tree, move each
known flat copy to the same path the file has on the guest, relative to
the guest root. For example, to move an existing health check for `web`,

```sh
cd /etc/labctl/guests
git status --short
mkdir -p web/usr/local/libexec/labctl
git mv -- web/health web/usr/local/libexec/labctl/health
git diff --cached --summary
git commit -m "Move web health mirror to its guest path"
git log --follow -- web/usr/local/libexec/labctl/health
```

Commit the moves separately from content changes to preserve rename
history. Repeat for known scripts such as `web/update`. If both copies
exist, compare them privately before resolving the conflict. Leave unrelated
notes alone. Labctl refuses conflicting flat copies. The health check
recognizes both layouts when detecting a missing guest script.

## Review and capture

```sh
labctl capture --dry-run web
labctl capture web builder
labctl capture
```

Omitting names selects all guests. Disabled and stopped guests are skipped.
Discovery covers commands, health, preflight, helpers under the guest code
directory and eligible configuration. Only changed candidates are fetched.
Each transfer rechecks the guest and must match the scanned mode, size and
digest. The mirror records contents only. Newly written files have mode 0600.

Review paths, sizes and the first changed line number. Contents stay out
of terminal output. Inspect the original on the guest for context. A single
`[y/N]` prompt covers the listed writes. Use `--dry-run` for noninteractive
review. One review permits 512 changes and 32 MiB of combined old and new
contents. Select fewer guests if necessary.

Missing files remain in the mirror and cause a nonzero exit. Investigate on
the guest before deciding whether to retire a copy in Git. An incomplete
scan, unsafe transfer or conflicting local edit blocks the batch. Resolve
local edits and ignored paths before retrying.

## Verify or undo

```sh
cd /etc/labctl/guests
git status --short
git diff -- web
```

Inspect new files separately. Stage and commit individual reviewed paths
yourself. To discard a captured change to a tracked file, first check that
there are no later edits, then use `git restore --worktree -- PATH`.
Move unwanted untracked files aside individually. To reverse a committed
migration, revert its dedicated commit after handling later edits.

Labctl prepares all transfers before replacing files. Replacement is atomic
per file. After an interruption, check Git status for completed changes
and look for empty directories or leftover temporary files. The private repository and
its history survive uninstall. Restoring a mirror never changes the guest.
