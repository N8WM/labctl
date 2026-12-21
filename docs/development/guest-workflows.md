# Guest workflows

Design proposal for [#40](https://github.com/N8WM/labctl/issues/40).
For current behavior see [guest setup](../configuration.md).

Keep one executable per operation. Let the guest choose how to organize
its work. Start with an update script and add other operations only when
needed. Defer a manifest until multiple sites need the same orchestration
logic. This keeps direct execution on a guest useful even without Proxmox.

## Compare the same two guests

The simple guest only upgrades packages. The application guest upgrades
packages, then backs up application data before deploying a changed image.
The backup covers the deployment only.

| Model | Simple guest | Application guest | Cost |
| --- | --- | --- | --- |
| Explicit calls | `update` runs package work | `update` calls `packages`, then `backup` and `deploy` if the image changed | No runner. Existing scripts can call shared helpers. The author handles errors and cleanup. |
| Numbered directory | `update.d/010-packages` | Add `020-backup` and `030-deploy` | Easy ordering, but each phase needs a runner, shared condition and cleanup policy. A matching file can silently change the order. |
| Guest-local TOML | `update = ["packages"]` | `update = ["packages", "backup", "deploy"]` | Explicit order, but standalone use now requires an interpreter. An ordered list alone cannot express the shared condition or cleanup. |

In a synthetic ordering exercise, adding `015-copy` changed both numbered
workflows. The explicit calls and TOML lists kept their original order.
A manifest would also need review of the referenced files. Avoid directory
scanning, automatic hooks, expression evaluation and shell command strings.
If a manifest becomes useful, start with a list of fixed local names and
leave branching inside the guest helper. A CI language would also require
rules for variables, retries, cancellation and dependency resolution.

## Proposed guest interface

Use a single guest-local directory such as `/usr/local/libexec/labctl/`.
Only `update` is needed for an updatable guest. These names are proposals,
not installation instructions.

| Entry | Responsibility |
| --- | --- |
| `preflight` | Optional read-only prerequisites, such as space or access to a backup destination |
| `preview` | Optional read-only application changes, including an explicit unknown result when discovery fails |
| `update` | Guest lock, actual changes, safe stop points and cleanup |
| `health` | Connectivity and service checks using the existing health receipt |
| `backup` | Optional guest-owned operation invoked explicitly at the right point in an update |

A guest may split implementations into private helpers. For example, call
the same backup helper from the updater and from the guest terminal.
No helper becomes a host-callable operation simply by existing.
See [backup coordination](backups.md).

## One batch decision

1. Resolve eligible targets and validate the reviewed entry points and
   dependencies before launching any guest code. An optional operation
   that was never configured can be absent. A missing previously reviewed
   operation requires review.
2. Run inexpensive readiness checks before asking for approval. Collect
   the preview once and use it for both summary and details. Keep
   `plan --packages` on cached data. Fresh APT preparation may write indexes
   and issue a one-use receipt. Keep it explicit in update preparation and
   separate from read-only preview and preflight.
3. Present interruptions and blocking issues together. Keep one confirmation
   for the batch. Cancellation leaves any refreshed indexes in place and
   starts no backup or upgrade.
4. After approval, revalidate identity, permissions, reviewed content and
   volatile prerequisites. Reuse checks within a phase. Repeat a guest
   preflight only when its evidence can go stale. When unsure, recheck.
   Block an unexpected change in approved scope. Never infer approval from
   an earlier standalone check.
5. Dispatch once through the [existing transport](architecture.md#transport-adapters).
   The guest holds its lock, consumes prepared APT evidence once and runs
   the same update body as a standalone invocation. Direct invocation
   without a receipt performs its own refresh. Keep current log streaming,
   cooperative stop boundaries and independent service health checks.

## Plan versus outcome

A mandatory `--should-skip` would add a separate call for each step.
A legacy script might treat the flag as an update. Even a correct
answer can expire between preview and execution. For example, if another
job already installed the expected image, report a skip at execution.
A zero package count says nothing about application work.

For [#32](https://github.com/N8WM/labctl/issues/32), let a preview identify
a step and return planned, no work or unknown, with optional versions.
For [#3](https://github.com/N8WM/labctl/issues/3), use the same stable step
ID in an optional, versioned record of observed outcomes. Example payload:

```json
{"version":1,"steps":[
  {"id":"packages","status":"succeeded"},
  {"id":"backup","status":"skipped","reason":"Image already current"},
  {"id":"deploy","status":"skipped","reason":"Image already current"}
]}
```

- Reserve `not_started` for steps known to be blocked before dispatch.
  `failed` needs a confirmed failure. Use `interrupted` only for a confirmed
  stop and `unknown` for lost completion. Missing reports remain unreported.
- Preserve the original failure and any cleanup failure. A successful
  health check cannot erase either. A missing or malformed receipt cannot
  turn a failed command into success or authorize a retry.
- Keep raw output separate. Before implementation, test a bounded result
  channel across LXC, SSH and QGA, including interrupted reads. Validate
  unique step IDs, allowed states, size and printable reasons. Never parse
  arbitrary log text as a receipt. Retain the wrapper exit and independent
  health result even if step details are unavailable.

## Trust and migration

1. For [#37](https://github.com/N8WM/labctl/issues/37), share ownership,
   path and permission checks across the current entry points first.
   Include helpers invoked during preparation. Use fixed arguments, exact
   sudo grants and the least privilege needed for each operation.
2. For [#4](https://github.com/N8WM/labctl/issues/4) and
   [#38](https://github.com/N8WM/labctl/issues/38), compare the declared file set
   and digests against a reviewed baseline before execution. Check helper
   and manifest changes too. Keep capture explicit and private. Never
   deploy from the mirror or auto-approve a change. A compromised guest
   can misreport its own files.
3. Pilot the directory on one simple guest and one multi-step guest.
   Stage scripts, review dependencies and sudo rules, update path references
   in APT receipt validation and capture, then switch under the maintenance
   lock. Test local invocation, all transports and rollback with fixtures.
   Restore old paths, permissions and inventory together on rollback.
   Never guess a legacy wrapper's capabilities by trying flags.
4. The proposal adds no runtime or state. Before adopting any new layout,
   document its ownership and removal. Preserve guest scripts, configuration,
   backup data and private history across host upgrades and uninstall.
   Include retained locations in the receipt. Avoid maintaining two permanent
   execution models.
