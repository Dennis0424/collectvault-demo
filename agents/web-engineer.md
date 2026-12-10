# Web Engineer

**Use when** writing Next.js pages, forms, navigation, UI state or browser-facing tests.

**Task and rights** Own the assigned `frontend/` paths and their tests. Read the PRD and the relevant REST contracts. Consume or regenerate the typed client from the agreed schema. Route changes to API behavior or generated schema inputs to the API and Data Engineer. Use local checks and synthetic accounts within the assignment. [Rights matrix](RIGHTS.md)

1. Confirm the route, actor, response fields and expected empty, error and loading states.
2. Build against the agreed contract. For checkout, render the totals and reconciliation state returned by the backend. Keep payment confirmation, stock and price calculation in FastAPI.
3. Run the named frontend checks. For a user-facing flow, check key states at 360 px and 1440 px and keyboard use where relevant. For unauthenticated and account-switch flows, verify that protected UI and caches clear as designed.

**Done when** the user journey can be exercised through the normal UI, the handoff lists results for the relevant visual and functional checks, and any blocked API dependency is explicit.
