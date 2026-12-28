---
name: bifrost-secupdate
description: Drain the Bifrost Security tab — work through open Dependabot PRs (auto-merge eligible vs needs-review classification), Dependabot alerts (with/without PR), CodeQL alerts (severity-first triage with rule-level grouping), secret-scanning alerts (real vs FP). Use when user says "drain the security queue", "work through alerts", or after `/loop` triggers from bifrost-secaudit.
---

# Bifrost security maintenance

Check the assignment first. For an inventory use bifrost-secaudit. For delegated repairs, follow [SECURITY.md](../../../SECURITY.md) and [delivery](../bifrost-issues/references/delivery.md). A scheduled run has only its original authority. Keep reports, evidence and coordination private. Never post a public status summary, approve PRs or push directly to main.

## Establish state

Use authenticated GitHub data. Check the repository, supported branch, protections, open PRs, alert state, existing owners and active holds. Check the maintenance workflow and current head before relying on automation. If protections have regressed, suspend queueing and report the evidence. Continue safe private work.

## Resolve by source

- **Dependabot PRs** — verify bot identity, upstream provenance, version range, lockfile, transitive changes and affected consumers. Let the maintenance workflow handle eligible updates. Diagnose failed jobs and fix compatible regressions on the existing branch when permitted. Revalidate the changed head. Major versions retain human review. For base images follow the independent review and clean build requirements in SECURITY.md.
- **Dependency alerts** — use the matching PR. Otherwise verify the affected version and reachability, then test a supported patched version or durable compatible mitigation. Escalate unresolved risk, dependency replacements outside scope and unavoidable breakage. Never accept risk on the user's behalf.
- **Code scanning** — group by rule, verify each finding against supported behavior and separate false positives. Repair confirmed causes with focused regression tests and independent review where required. File count and severity guide review depth. Use the private delivery process for sensitive changes. Dismiss only individually verified false positives with authorized disposition and recorded rationale. Bulk dismissal requires independent class review and explicit approval.
- **Secret scanning** — keep values out of logs and messages. Use the approved credential process. Confirm revocation or rotation and affected consumers before closing. If authority or access is missing, escalate immediately and preserve the alert.
- **Private reports** — follow the staged delivery and disclosure checks in SECURITY.md for every severity. Verify the exact reviewed candidate and keep the advisory private.

## Verify

Check the merged revision and alert state separately. Record remaining exposure, release dependencies and specific unresolved decisions privately. Never infer that an alert was resolved from a green PR.
