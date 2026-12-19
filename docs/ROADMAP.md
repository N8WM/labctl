# Labctl roadmap

For current features, see [installation](install.md), [maintenance](PREVIEW.md),
[startup checks](BOOT.md) and [releases](RELEASES.md).

## Further work

- [ ] Standardize standalone wrapper stages, partial failures, cleanup
  reporting and health receipts while keeping independent guest operation.
- [ ] Extend [manual guest capture](BOOT.md#version-control-and-rollback)
  to reviewed wrapper and helper changes. Compare hashes, bound reads,
  skip offline guests and preserve local edits. Never deploy from a mirror.
- [ ] Verify retention with eligible records and standalone package
  refresh behavior. Measure preparation separately from execution.
- [ ] Review redirected output and operator-selected retries for confirmed
  failures. Never retry an uncertain update automatically.
- [ ] Evaluate bounded parallel updates for independent guests. Stop
  scheduling on shared failures and let work already in progress finish.
- [ ] Continue optional guest agent adoption with per-VM verification
  and an independently tested fallback.
- [ ] Generate local Markdown reports from saved evidence, compare runs
  and support redacted exports. Use sample size and absolute thresholds
  for timing changes. Treat all log content as untrusted data.

### Daily security checks — planned

Keep maintenance operator-initiated. Run a separate daily read-only
check on the host and running guests. Never start guests, refresh APT indexes,
install packages or reboot as part of this check. Skip intentionally parked
guests. Record coverage gaps for expected targets that cannot be checked.

- [ ] Start with Debian and Ubuntu distribution packages. Verify index
  freshness and use structured APT origin and version data to identify
  available security fixes, including fixes superseded by newer candidates.
  A pending package count alone says nothing about urgency. Mark stale or
  unavailable data unknown. Show coverage separately for Proxmox-specific
  packages, third-party repositories, containers running Docker images and
  standalone applications until reliable sources exist for each.
- [ ] Add urgency only where machine-readable vendor evidence matches the
  distribution release, source package and installed version. Use Debian
  version comparison and respect backports and vendor exclusions. Record
  advisory ID, source, timestamp, vendor priority and fix availability.
  Use [Ubuntu priorities](https://ubuntu.com/security/cves/about) and the
  [Debian tracker](https://security-tracker.debian.org/) on their own terms.
  Never infer risk from package names, changelog urgency or upstream versions.
- [ ] Mark a confirmed affected package urgent for vendor critical priority
  or a matching CVE in [CISA KEV](https://www.cisa.gov/known-exploited-vulnerabilities-catalog).
  Distinguish a fix available now from mitigation or review needed.
  Other verified security updates warrant a warning even if urgency is
  unknown. Missing feeds must never clear an existing alert.
- [ ] Collect once, save findings and reuse them for reports and existing
  notifications. Alert promptly on new or escalated urgent findings, group
  other changes and persistent coverage problems, and suppress repeats.
  Keep feed failures independent of update execution. Test offline with
  affected, fixed, backported, ambiguous, stale and offline fixtures before
  enabling scheduling or delivery. Check against vendor advisories first.

## Backlog and boundaries

- [ ] Consider opt-in recurring health checks using the same read-only probes
  and notification layout. Skip planned downtime, avoid overlap with
  maintenance and startup checks, and decide cadence before enabling a
  timer. Keep interactive health checks silent.
  - Track each guest or service check independently across scheduled runs.
    Send one alert on the first confirmed failure and suppress repeats
    while that outage continues.
  - On confirmed recovery, send one back-online notification and clear
    suppression so the next outage triggers a fresh alert. Skipped or
    inconclusive checks must never count as recovery.

Optional read-only analyzer consuming versioned results outside the execution
path. Store evidence-linked suggestions separately, with human review.
No AI dependency, external upload or remediation authority. Defer automatic
resume, package repair, application rollback and reboots. Reconnecting to observe
an existing operation is safe to retry. Executing it again is a separate decision.
