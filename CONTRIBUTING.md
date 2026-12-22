# Contributing to Labctl

[GitHub Issues](https://github.com/N8WM/labctl/issues) is the source of truth
for the public backlog. Search [open and closed issues](https://github.com/N8WM/labctl/issues?q=is%3Aissue)
before proposing work. Describe current behavior, the change you want and
how to verify it. Record scope changes and completion evidence in the issue.

## Set up a checkout

Fork the repository if you need push access. Clone your fork or the upstream
repository, then create a topic branch. The example below uses upstream.

```sh
git clone https://github.com/N8WM/labctl.git
cd labctl
git switch -c docs/guest-setup
./bin/labctl --help
```

Use Python 3.11 or newer. On a configured Proxmox host, the checkout uses
the live inventory and maintenance lock. Run tests on an isolated Linux
machine. Avoid testing changes against live guests.

## Make a change

- Read the [architecture](docs/development/architecture.md) and
  [transport adapters](docs/development/architecture.md#transport-adapters) for execution rules.
- Keep site files, credentials, hostnames and raw logs private. Use synthetic
  examples and check your Git author and email before pushing.
- Include regression tests for behavior changes. Follow the [testing guide](docs/development/testing.md)
  and update the relevant [operator guide](docs/usage.md).
- Keep changes to packaging and release verification consistent with the
  [maintainer guide](docs/development/releases.md).

## Write operator guides

Open each page or major section with what the task accomplishes and when
to use it. Put working commands, a field reference or a complete example
next. Say where to run commands and flag side effects before the reader
acts. Put explanations and edge cases afterward.

Keep one source for each procedure. Link to advanced steps where readers
need them. Check examples against the CLI or configuration parser and
verify links after moving sections.

## Review the installation footprint

When scoping a change, identify what it creates, modifies or retires on
the host or guests. Include files created on first use, timers, enabled
services, caches, logs, package sources and shared dependencies. Record
the expected cleanup in the issue before adding persistent state.

- Reuse existing paths and ownership checks. Share definitions between
  setup and removal where possible. Keep unrelated refactoring separate.
- In the same PR, update the [uninstall preview and receipt](docs/install.md#uninstall).
  Remove only verified, unchanged Labctl-owned items. Preserve site data,
  shared dependencies and uncertain files. List retained locations concisely
  and document any shared or guest resources left in place.
- Account for upgrades from older versions, rollback and reinstall.
  Add [lifecycle tests](docs/development/testing.md#test-footprint-changes)
  and update the operator guide before merging.

## Open a pull request

Target `main` and link the issue. For release notes, maintainers label the
pull request itself with the most relevant category (`bug`, `enhancement`,
`documentation` or `testing`). Unclassified changes appear under **Other changes**.

Explain what changed, how you tested it
and what remains unverified. Review the complete diff and wait for the
required `test` check. Maintainers use rebase merges. A merged change
becomes available to release users when a maintainer [publishes a release](https://github.com/N8WM/labctl/releases).
