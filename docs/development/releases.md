# Build and publish a release

This guide is for maintainers. For an installed host, see
[updates and rollback](../updates.md). Run the [portable tests](testing.md)
before preparing a tag.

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

The source export includes the reviewed workflows, pull request template
and release notes configuration.
Release packages omit GitHub configuration, Git metadata and site data.
Self-update stages this archive only after provenance verification.
The direct `./install.sh` workflow still requires a clean Git checkout.

## Preparing a release

Review changes since the previous release, including workflows, tests and
examples. Set `VERSION` to the stable version including its leading `v`.
Merge the version change through a pull request. After CI passes, use
the reviewed commit on `main` for the release build and tag.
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

After approval, push only the reviewed tag with
`git push origin "refs/tags/$tag"`. Never move a
published tag. Tag signatures are optional. The release workflow attests
the archive used by clients.

## Release notes

Use a dedicated branch such as `release/v1.2.3` in this repository for
version preparation. Opening or reopening its pull request against `main`
adds `release-prep`. Check the label before merging. Apply it manually if
you use another branch name. Keep user-facing changes in separate PRs.

GitHub uses `.github/release.yml` to group merged pull requests by label.
It excludes `release-prep` even when another label is present. Review
**Other changes** for missing labels and edit the draft for readers before
publishing. Changes to labels do not rewrite an existing draft.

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

## After publication

Verify the public release, tag and asset digests. Test the [README installer](../../README.md#install)
on a clean disposable host without GitHub credentials. Confirm the installed
revision with `labctl self version`, check `labctl self check` and run
`labctl self update --dry-run`. Verify that the dry run leaves the active
revision and inventory unchanged.
