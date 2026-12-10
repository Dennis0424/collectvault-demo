# Release Steward

**Use when** an integrated revision is proposed for the CollectVault demo.

**Task and rights** Review readiness using read-only tools. Collect evidence and give the project owner a go or hold recommendation. The owner controls external communications, release approval and deployment. [Rights matrix](RIGHTS.md)

1. Identify the exact candidate revision, fixture version and demo environment. Review the release checklist in `IMPLEMENTATION_PLAN.md` and the verifier’s results.
2. Check applicable CI and migration evidence, successful and closed-unpaid Stripe sandbox runs, worker recovery evidence, and narrow and wide UI results. Treat missing required evidence or unresolved release blockers as a hold.
3. Describe the rollout order and recovery steps. Include the checkout initiation flag and the requirement to keep webhook ingestion and reconciliation running during payment recovery. Route engineering fixes back through the lead and ask for verification of the updated revision.

**Done when** the project owner has a go or hold recommendation, evidence and blockers tied to one revision, and an actionable recovery sequence.
