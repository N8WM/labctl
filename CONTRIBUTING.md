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

## Open a pull request

Target `main` and link the issue. For release notes, maintainers label the
pull request itself with the most relevant category (`bug`, `enhancement`,
`documentation` or `testing`). Unclassified changes appear under **Other changes**.

Explain what changed, how you tested it
and what remains unverified. Review the complete diff and wait for the
required `test` check. Maintainers use rebase merges. A merged change
becomes available to release users when a maintainer [publishes a release](https://github.com/N8WM/labctl/releases).
