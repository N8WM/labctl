# Backup coordination

Design proposal for [#39](https://github.com/N8WM/labctl/issues/39).
Start by recording backup outcomes from guest updates. The guest knows
which data must be consistent and which change needs protection.
Keep backup creation out of discovery, preflight, preview and health.
Do not assume that finding a script named `backup` makes it safe to run.

## Place the backup before the change it protects

| Example | Scope and exclusions | Decision point |
| --- | --- | --- |
| Live database export | Selected database at a consistent point, excluding files and other databases | Before a schema migration. Check the export completed and can be read. |
| Configuration archive | Selected settings and metadata, excluding application data | Before rewriting configuration. Check the expected entries are present. |
| Offline application copy | Selected data while the writer is stopped, excluding the operating system | Before replacing the application. Include downtime in the batch preview. |
| External VM backup | Included disks at the recorded time. External storage and application consistency need separate evidence. | Before the first change requiring VM recovery. Check target identity, coverage, completion and age. |

For example, an updater can install unrelated packages, then back up a
database immediately before deploying a new image. If package installation
could change that database, move the backup before package installation.
A single fleet-wide backup phase cannot encode both cases.

## Choose the owner

- **Guest-managed step, recommended first.** The updater checks the need
  under its lock and calls the reviewed helper once. Report the result
  using the [step contract](guest-workflows.md#plan-versus-outcome).
  Existing guest tools retain scheduling, rotation and restore procedures.
- **Explicit standalone operation, defer.** Consider a host command only
  if operators need to coordinate independent backups. It would need an
  enrolled entry point, a scope and interruption preview, confirmation,
  distinct permissions and the same guest lock. Reuse the guest helper.
- **External backup evidence.** Accept a completed job only under an explicit
  local policy for target, data scope, consistency and maximum age. Evaluate
  freshness again at the change. Reject missing, future or incomplete
  evidence. If no suitable evidence exists, follow the declared fallback
  or block the protected change. Avoid launching a duplicate external job.

## Failure and cancellation

For a required offline copy, acquire the guest and backup locks in a
consistent order, check destination readiness and record whether the
service was running. Arrange cleanup before stopping the writer. Confirm
it is stopped before copying. Verify the copy, restore only services this
operation stopped and check readiness before deploying.

| Observation | Outcome |
| --- | --- |
| No deployment needed | Skip the conditional backup and deployment with a reason. |
| Destination unavailable or another job owns the lock | Block required work. An explicitly optional backup may fail visibly while independent work continues. |
| Copy failed after stopping a service | Attempt cleanup. Preserve the copy failure and do not deploy. |
| Copy succeeded but restart failed | Keep the backup evidence, report the restart failure and stop dependent work. |
| Both failed | Record both failures and flag operator intervention. |
| Cancellation | Stop at a safe boundary after cleanup. Never kill a writer mid-copy to satisfy a host cancellation. |
| Connection lost | Mark completion unknown. Inspect the guest before retrying. A hard crash can prevent cleanup. |

## Evidence to retain

Readiness, successful creation, integrity verification and a tested restore
answer different questions. A zero exit alone does not establish restore
readiness. A possible optional extension to a step result is:

```json
{
  "id": "backup",
  "status": "succeeded",
  "scope": "application-db",
  "completed_at": "2026-05-02T01:04:00Z",
  "reference": "export-42",
  "integrity": "verified",
  "restore_test": "unknown"
}
```

Use a short opaque reference and a documented local scope. Keep destinations,
credentials and contents out of reports. Missing evidence stays unknown.
Store any future results with existing private run history. History pruning
must never remove backup data. Guest or external storage, retention rules
and restore tooling remain operator-owned across upgrade and uninstall.

## Fixture findings

A temporary shell fixture recorded actions instead of touching services
or storage. Nine cases covered a successful deployment, an initially
stopped service, no change, contention, unavailable storage, failed copy,
failed restart, both failures and cancellation. The combined failure
returned only the cleanup exit code. The trace retained both causes.
This is why the result needs a separate cleanup outcome. These exercises
tested control flow only. They provide no evidence of data consistency.

## Next experiment

For [#3](https://github.com/N8WM/labctl/issues/3), use a fake helper and
destination to exercise the table above, including a service initially
stopped, a stale external job and partial success. Keep a successful copy
distinct from a successful deployment. Defer a standalone command, automated
restore and new storage until a concrete workflow needs them.
