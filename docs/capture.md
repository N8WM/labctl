# Capture guest files

Capture copies guest files to a private Git working tree for review.
The guest remains authoritative. To check what changed before an update
without copying files, use [`labctl review`](configuration.md#review-guest-files).

Run as root on the host after [setting up the mirror](#set-up-the-mirror).

| Scope | Preview only | Review and confirm writes |
| --- | --- | --- |
| One guest | `labctl capture --dry-run web` | `labctl capture web` |
| Selected guests | `labctl capture --dry-run web builder` | `labctl capture web builder` |
| All enabled, running guests | `labctl capture --dry-run` | `labctl capture` |

By default, capture covers `/usr/local/libexec/labctl/` and the optional
`/etc/labctl/workflow.toml` on each guest. [Site capture rules](#site-capture-rules)
can change the selection. Capture never deploys files, runs scripts or
approves inventory digests. Updates and health checks leave the mirror alone.

## Set up the mirror

Use a root-owned directory without symlinks or group or other write access.
If you already track `/etc/labctl` in Git, create just the guests directory.
Otherwise initialize a private repository there once.

```sh
install -d -m 0700 /etc/labctl/guests
git -C /etc/labctl/guests init
```

Keep the repository private. Move secrets outside the selected paths before
capture. Review the [capture rules](#site-capture-rules)
for site exclusions and the [discovery limits](#guest-file-discovery).
Protected names are skipped. Binary data, invalid UTF-8 and common credential
patterns can block a transfer. These checks cannot identify every secret.
Sudoers files require an [explicit include](#site-capture-rules).
Excluded configuration outside the code directory is skipped before access.

If the mirror contains older flat copies, [migrate them](#migrate-flat-copies) first.

## Review and capture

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

## Site capture rules

Create `/etc/labctl/footprint.toml` on the **host** only to change what gets
copied. The [release manifest](../updater/footprint.toml) supplies defaults.
Keep that manifest separate. These are the only two kinds of tables the
site file accepts.

```toml
[capture]
include = ["/etc/systemd/system/worker.service"]
exclude = ["*.bak", "cache/"]

[guests.web.capture]
include = ["/etc/nginx/sites-available/web"]
exclude = ["*.local"]
```

The web guest inherits the worker file and both site exclusions. It adds
the nginx file and its own exclusion. Other guests get only the site
changes. Duplicate entries count once. Omitted or empty arrays keep all
inherited settings. To undo a rule, remove it where it was declared.

- **include** accepts exact absolute guest file paths. Use letters, digits,
  underscores, dots, plus signs, hyphens, `@` and `~` in path components.
  No globs, variable expansion or directory traversal. An include cannot
  add a recursive root or authorize reading credentials.
- **exclude** uses case-sensitive paths. A leading slash anchors a pattern
  at the guest root. Otherwise it can start at any directory. Use `*` and
  `?` within a component and `**` as a whole component for zero or more
  directories. A trailing slash matches descendants. Negation and character
  classes are unsupported.

**The first matching level decides.** Check guest rules first, then site
rules, then release defaults. Within one level an exclusion beats an exact
include. Mandatory protections always apply.

For example, the site above excludes `*.bak`. To capture one exception
on `web`, add its exact path to the guest's `include` list. Other backup
files remain excluded. If `web` also excludes `*.bak`, its own exclusion
wins. The same rule lets a site include override a release convenience
exclusion. Omitting a pattern never cancels an inherited exclusion.

Keep secrets outside capture locations. A site exclusion is a preference
that a guest-specific rule in this same host file can override. Guests
cannot set those rules themselves.

To archive a sudo rule, add `"/etc/sudoers.d/labctl"` to the relevant
`include` array only if the transport can already read it. Never broaden
access for capture. To omit a health script from the mirror while still
running it, add `"/usr/local/libexec/labctl/health"` to `exclude`.
The [health-only helper](health.md#version-control-and-rollback) respects
exclusions and never fetches additional selections.

Keep the file root-owned, preferably mode
0600, with root-owned parents. Neither the file nor its parents may be
symlinks or writable by group or others. Use a regular file with one hard
link at most 64 KiB in size.

Invalid rules, unknown guests and an unsafe host policy file stop capture before any guest
is contacted. Keep secrets out of the code tree. Filename filters alone
cannot identify sensitive contents. Exclusions leave existing copies intact
and do not affect execution, health checks, required digests or trust checks.

Upgrades and rollback preserve this file. Each supporting release applies
its own defaults. Review new selections after switching releases. Older
releases without site rules ignore exclusions, so check support before
capturing again. Removing the file restores shipped defaults.

## Guest file discovery

Discovery is read-only. Review and maintenance scan the guest code
directory. Explicit capture also checks configured paths elsewhere. It never
executes discovered scripts, changes permissions or writes to a mirror.

For readable files it returns guest-relative paths, permission bits, byte
counts and SHA-256 digests. File contents stay on the guest. An exclusion
from capture can still leave a digest available for integrity review.
Protected names such as `.env` are skipped before hashing. Keep secrets
outside the tree. Names alone cannot identify every secret.

| Result | Meaning |
| --- | --- |
| Absent | The expected path was missing. Check whether that guest needs it. |
| Excluded | A protected name was skipped. No file digest is available. |
| Unsafe | Check ownership, links, file type, parent permissions or command mode. |
| Changed | A file or directory changed during inspection. Retry after edits finish. |
| Inaccessible | Check access as the transport account. Discovery never elevates permissions. |
| Offline or unavailable | The guest was stopped or the transport could not confirm a result. |
| Limit, timeout or invalid | Inspect size, depth and connectivity. No usable scan was returned. |

A scan permits at most 512 visited entries including directories, 512 result
rows, 32 levels, 1 MiB per file and 16 MiB of file data in total. The guest
probe has 30 seconds. Requests are limited to 64 KiB and transport replies
to 512 KiB. An incomplete result cannot establish that the guest is unchanged.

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
