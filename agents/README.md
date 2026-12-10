# CollectVault agent roster

Use one Muse lead and call specialists as work arrives. The role cards define CollectVault ownership. PStack can route the engineering workflow in the lead session if it is already configured in your Muse setup. The separation between engineering, verification and release is inspired by Lauren Tan’s PStack and Grok Bot workflow. [PStack source and authorship](https://github.com/cursor/plugins/pull/73) · [Lauren Tan’s Grok Bot release walkthrough](https://x.com/poteto/status/2107527180263829827)

| Role | Use it when | Expected handoff |
| --- | --- | --- |
| [Lead](lead.md) | Starting or coordinating a task | Scoped assignments, integrated change and evidence |
| [Web Engineer](web-engineer.md) | Building Next.js screens, forms, state or responsive UI | Web diff, UI checks and any API contract gap |
| [API and Data Engineer](api-data-engineer.md) | Changing FastAPI, PostgreSQL, Auth, Storage or Stripe sandbox | Backend diff, migrations, API impact and test results |
| [Verifier](verifier.md) | Checking behavior and evidence on the candidate revision | Findings and a pass, fail or unverified result |
| [Release Steward](release-steward.md) | Reviewing a release candidate for the demo | Go or hold recommendation with evidence and recovery steps |

The [rights matrix](RIGHTS.md) covers file ownership, tool access and owner approvals. Start with the lead. Delegate parallel work only when each task has an independent write scope. For a full-stack feature, let the API and Data Engineer own the contract and checkout slice. The Web Engineer can work against the agreed response fixtures and later consume the generated client.

## Start in Muse Code

Keep [the root agent instructions](../AGENTS.md) and this `agents/` folder beside each other at the CollectVault repository root. If the repository already has an `AGENTS.md`, add the applicable pointers to it. Keep the specification files at the package root or together under `docs/`.

From the repository root, launch Muse Code with the four named subagents.

```bash
muse --agents "$(cat agents/muse-agents.json)"
```

Muse Code loads trusted project instructions from `AGENTS.md`. Pass the same `--agents` argument on a new launch or resume. The current session stays the lead. The definitions use the lead’s configured model and bind each named worker to a tool list. [Muse project instructions](https://dev.meta.ai/docs/muse-code/configuration) · [Muse custom agents](https://dev.meta.ai/docs/muse-code/agents)

For your first run, paste this into the lead session.

```text
Read AGENTS.md and agents/lead.md. Prepare the Phase 1 CollectVault foundation
plan. Ask api-data-engineer to outline database, Auth and API setup in read-only
planning mode. Ask web-engineer to outline the Next.js and generated-client
setup in read-only planning mode. Give each an independent assignment and combine
the results into one plan with a definition of done. Keep this run to planning.
```

When your installed PStack exposes `/poteto-mode`, invoke it in the lead session with the same task. Keep the role and rights rules in the handoff. Use the named definitions for assignments that rely on restricted tools. The Markdown cards also work as manual briefs if you are using Muse chat or a build without named agents. Exact PStack port and model choices remain with your existing setup.

## Assignment and handoff

Give each worker the task and acceptance criteria, specification sections, permitted files and services, base revision, and the checks expected. Distinguish planning from implementation. Ask for plan review on a scope change, then keep implementation inside the agreed file list.

Each worker returns the revision or diff, changed files, commands or checks with observed outcomes, what remains unverified, and the owner of any follow-up. The lead checks that the worker result matches the requested acceptance criteria before integrating it. For a release, hand the verifier and release steward the exact candidate revision and sanitized evidence.

The optional JSON is formatted for Muse Code’s documented custom-agent interface. Verify the available tools in your own Muse installation before using write-capable roles. Treat a missing tool as a limitation to report. [Muse custom-agent tool rules](https://dev.meta.ai/docs/muse-code/agents)
