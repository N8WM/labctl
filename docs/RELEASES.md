# Labctl releases

See [installation](install.md) for the curl command, local checkout,
manual installer verification and host requirements.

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

Automatic checks skip self commands, noninteractive sessions, managed
workers, JSON output, pipes and redirects. Set `LABCTL_NO_UPDATE_CHECK=1`
to suppress them entirely. The local inventory and maintenance checks
remain independent of release discovery. No guest or host inventory
is sent to GitHub.

The host stores metadata, notification times and nonblocking locks in
`/var/cache/labctl/`. Checks require only public release metadata from
GitHub. They never fetch release assets or authorize an installation.
Self-update verifies the release independently of the cache.

## Managing Labctl itself

```sh
labctl self version
labctl self check
labctl self update --dry-run
labctl self rollback --dry-run
```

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
local builds. A root dry run ends here. Review the commit and run
`labctl self update` to activate. To pin a version, pass `--tag` with
the same release tag to both commands. The
live command verifies the download again and checks the active release
under the maintenance lock before switching.

Stable installs reject lower versions and changes to the commit for the
currently installed version.
Local development installs may have only a commit revision. Use
`labctl self rollback` for the previous release. The equivalent source
command is `./install.sh --rollback`. Keep it available if rolling back to
an older CLI without self commands. Rollback changes code only. Preserve
compatible site settings separately. No self command performs package
maintenance or reboots a guest.

## Development

Use `./bin/labctl` from a reviewed checkout. On a configured host this
uses the live inventory and maintenance lock. Run `./tests/run --portable`
as root on an isolated Linux test host to test against fixtures.

After editing `bootstrap.py`, run `sha256sum bootstrap.py` and update
`digest` in `install.sh` in the same change. The portable tests exercise
the piped launcher with the actual bootstrap. A stale digest fails CI.

## Portable build

Run `./scripts/check-package /tmp/labctl-snapshot` from a reviewed clean
checkout on an isolated Linux build machine. Choose a new absolute output
directory outside the tree. Use Git with `archive --mtime` support, Python
3.11+, Bash, GNU tar and coreutils, OpenSSH, util-linux and root or
passwordless sudo for the isolated test runner. Never run an untrusted pull
request as root on a deployment host.

The command builds two archives from the committed tree with normalized
timestamps, checks byte equality and the SHA-256 checksum, then runs
`tests/run --portable` from an extracted copy without any site fixtures.
It writes the archive and `SHA256SUMS` only after success. For a release
pass the exact committed VERSION as a second argument, for example
`./scripts/check-package /tmp/labctl-build "$(cat VERSION)"`. The snapshot label is
reserved for tests. Byte equality is checked within one build environment.

The source export includes the two reviewed workflow files.
Release packages omit those workflows, Git metadata and site data.
Self-update stages this archive only after provenance verification.
The direct `./install.sh` workflow still requires a clean Git checkout.

## Preparing a release

Review changes since the previous release, including workflows, tests and
examples. Commit the stable tag, including its leading `v`, in `VERSION`.
Run the portable build and test installation and rollback on a disposable
host. Inspect the exported files for secrets and deployment details.

Export from a clean checkout and inspect the archive.

```sh
export_dir=$(mktemp -d)
./scripts/export.py "$export_dir/source.tar"
tar -tf "$export_dir/source.tar"
```

After review, record the commit and bootstrap digest for independent
distribution. Tag that exact commit.

```sh
tag=$(cat VERSION) &&
  reviewed_commit=$(git rev-parse --verify HEAD) &&
  echo "$reviewed_commit" &&
  sha256sum bootstrap.py &&
  git tag -a "$tag" -m "$tag" "$reviewed_commit"
```

Publish the reviewed commit and tag only after approval. Never move a
published tag. Tag signatures are optional. The release workflow attests
the archive used by clients.

## GitHub Actions

The Portable package workflow tests pull requests, pushes to main and manual
runs with read-only repository access. Use GitHub-hosted runners. Review
workflow changes and protect main and release tags against unauthorized
creation, movement and deletion. Configure a `release` environment with a
`v*` tag restriction and review requirements before allowing release jobs.
Enable artifact attestations for the repository. Pin action changes to
reviewed commit IDs.

The workflow creates a draft. Clients can install it only after publication.

1. Ensure the workflow is on the default branch and the reviewed tagged
   revision. Confirm the tagged commit passed CI and matches VERSION.
2. In the same shell dispatch `gh workflow run release.yml --ref "$tag"`
   using the approved existing tag. Branch dispatch fails.
3. The build job tests the tagged package. A separate job downloads that
   exact artifact by ID without checking out source or executing the archive.
   It checks the tag target, attests the archive and verifies the bundle
   against the repository, workflow, tag, commit and hosted runner policy.
   Attestations can be public before publication of a draft.
4. Inspect the draft and generated notes. With authenticated maintainer
   access, download the assets and verify the bundle against the approved
   commit before extraction. The checksum file alone cannot establish provenance.

```sh
(
  set -eu
  repo=N8WM/labctl
  file="labctl-$tag.tar.gz"
  assets=$(mktemp -d)
  cd "$assets"
  gh release download "$tag" --repo "$repo" --pattern "$file" \
    --pattern "$file.json" --pattern SHA256SUMS
  gh attestation verify "$file" --bundle "$file.json" --repo "$repo" \
    --signer-workflow "$repo/.github/workflows/release.yml" \
    --source-ref "refs/tags/$tag" --source-digest "$reviewed_commit" \
    --deny-self-hosted-runners
)
```

Publishing is a separate manual decision. On failure inspect the run and
any incomplete draft before retrying. The workflow never edits an existing
release or moves a tag.
