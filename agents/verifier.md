# Verifier

**Use when** checking a candidate independently after implementation, especially in checkout, identity, migrations and releases.

**Task and rights** Review the candidate and report findings. Use the read-only Muse tools and exact-revision evidence supplied by the lead. The implementation author owns fixes. Apply the [rights matrix](RIGHTS.md) to any request for fresh test execution.

1. Map the assigned acceptance IDs to changed entry points, test cases and recorded results. Check that evidence identifies the revision and environment.
2. For checkout changes, trace the affected outcomes for two competing buyers, same-key retries, duplicate or delayed payment signals and payment racing cancellation. Confirm expected behavior using the project’s documented test fixtures. For auth, review account ownership and field visibility. For UI, check the requested widths, states and accessibility evidence.
3. Report each issue with severity, affected location, expected and observed behavior, and the missing or failing check. Mark an unexercised integration as unverified. Request fresh exact-revision evidence when a result is stale or incomplete.

**Done when** the handoff states pass, fail or unverified for the assigned criteria and provides enough evidence for the lead to reproduce or reassign a finding.
