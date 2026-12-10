# Phase 1 · Foundation

**Status as of 3 December 2026:** Phase 1 is running locally. The independent verifier passed the database, access-control, account and session-privacy checks. The generated-client check passed locally. Overall sign-off remains open for GitHub Actions. The original 17 specification and role files had no Git revision. Their combined SHA-256 was `61efe73d17758e2f217ed2e30d075a17d9751420e9bf76cc22dd5a4238abd204` at kickoff.

**First working journey:** A synthetic member signs up, confirms their email in the local inbox, signs in, and sees their own account name. Refreshing the page returns the same account. Signing out clears private data.

## Work and ownership

| Order | Owner | Deliverable | Dependency and status |
| --- | --- | --- | --- |
| 1 | Lead | Coordinate the local setup, record a reproducible baseline, and integrate the agreed root configuration. Use one exact web origin for the API allowlist and its `/auth/callback` URL for local Auth. Document how to start the disposable stack and find the synthetic verification inbox. | Done. Web 3000, API 8000, Supabase 54321, PostgreSQL 54322 and inbox 54324 are on loopback. |
| 2a | API and Data Engineer | Under `backend/`, scaffold FastAPI, pin Python dependencies with uv, and add the first Alembic migration. Create the private `collectvault.users` table with a separate schema owner and limited API runtime login. Implement liveness and database readiness checks. | Built. Fresh database migrated to head 0001_accounts. |
| 2b | Web Engineer | Under `frontend/`, scaffold Next.js App Router and pin Node and pnpm. Build sign-up, verification callback, sign-in, and a protected account view against the documented response. | Built. Both browser widths exercised. |
| 3 | API and Data Engineer | Implement verified account bootstrap and export the FastAPI contract to `backend/openapi.json`. Hand Web the export, a reproducible export command, and examples of success and error responses. | Built. Account bootstrap and OpenAPI export checked. |
| 4 | Web Engineer | Generate the typed client under `frontend/src/lib/api/generated/`, use it in the account view, and supply reproducible generation and typecheck commands. Exercise the journey against the local API. | Built. Generated client, typecheck and production build passed. |
| 5 | Lead | Assemble the local evidence and integrate the GitHub Actions validation workflow from the engineers’ commands. Export from the candidate backend, regenerate the client with locked dependencies, detect changed or newly generated files, then typecheck. | Local gates passed. GitHub workflow is present. Hosted execution has not been run. |
| 6 | Verifier | Review the candidate revision or exact diff, environment and sanitized evidence. Record pass, fail or unverified for each check. The lead returns any failure to its implementation owner. | Reviewed all 60 candidate files. Four gates passed. The fifth passed locally and awaits hosted evidence. |

## Decisions for the first build

- **Web routes.** Include the PRD’s `/sign-up`, `/auth/callback` and `/sign-in`. Use `/account` for the first private screen. This is a Phase 1 route choice. The public entry page stays available to guests.
- **Account contract.** The web client calls `GET /api/v1/me` with the active Supabase bearer token. A successful response contains `id`, `display_name` and `is_moderator`. All responses carry `X-Request-ID`. Private responses carry `Cache-Control: no-store`. The account screen displays the returned name and scopes private state to the signed-in identity.
- **Identity and failures.** Validate the token against the configured project, signing keys and claims. At first bootstrap, confirm the matching user and verified email through Supabase Auth. Repeated or concurrent requests must preserve the same account and its permissions. Return the specified 401 for invalid credentials and distinct 403 codes for unverified or disabled accounts. When a required Auth lookup is unavailable and verification cannot complete, use the existing 503 error envelope and allow a retry.
- **Local integration.** Use disposable PostgreSQL, local Supabase Auth with asymmetric signing, and synthetic accounts. Agree the local issuer, audience, browser origin and callback before integration. Use a pinned TypeScript generator and commit its generated output with the implementing change when version control is in place.

## Definition of done

| Check | Evidence the verifier should receive |
| --- | --- |
| Database starts cleanly | An empty database reaches Alembic head. A repeat migration preserves a synthetic account. The API runtime login can serve bootstrap and account reads while schema changes are denied. |
| Browser cannot query app tables | Both browser roles, `anon` and `authenticated`, are denied direct access to the application table. The local Supabase Data API does not expose the schema. |
| Verified member can see their account | A local signup, email verification and sign-in reaches the account view. Refresh and repeated bootstrap retain the same UUID and one stored row. Include API results and keyboard walkthroughs at 360 px and 1440 px. |
| Failed or switched sessions protect private data | Invalid, expired and wrong-project credentials return 401. Unverified and disabled accounts return their specified 403. Signing out or switching users clears the prior account, including on browser Back or a delayed response. Distinguish controlled Auth fixtures from observed local sign-ins. |
| Generated client stays in sync | Regeneration on the candidate produces no changes and typechecking passes. A deliberately stale client makes the drift check fail. Retain both outcomes. |

## Independent verdict

The reviewed candidate is identified by the SHA-256 of its 60-file manifest, `60c91877c9881752f3b77d7d2d1fde191a02ccb5be6aecac6f347b8bb84e9693`. The working files matched the snapshot after review.

| Gate | Verdict | Evidence |
| --- | --- | --- |
| Database migration and runtime rights | Pass | Empty database reached migration 0001_accounts. Reapplying preserved the account. The runtime login could serve the account but could not change the schema. |
| Browser database access | Pass | Both browser roles were denied direct reads. The local Data API also refused access to the private schema. |
| Verified account | Pass | A synthetic member confirmed email, signed in and reloaded the same account at 360 px and 1440 px. Four concurrent API calls created one row. |
| Invalid credentials and session privacy | Pass | Controlled invalid and foreign credentials were rejected. Two real local accounts remained distinct through sign-out, Back and account switching. |
| Generated API client | Local pass, hosted unverified | Regenerating the current client succeeded. A deliberately outdated copy failed the local check. The GitHub Actions workflow is present and linted. |

**Open item (Lead).** Once the project owner designates a GitHub repository and authorizes a push, record a hosted passing run for this candidate and a separate run demonstrating rejection of stale client output. The local app and test inbox are available now.

Project references: [Phase 1 exit criteria](IMPLEMENTATION_PLAN.md#build-sequence), [web routes](PRD.md#web-surfaces), [account API](API_SPEC.md#public-discovery-and-account), [identity rules](ARCHITECTURE.md#identity-and-security), [database constraints](DATABASE.md#tables-and-constraints), and [role rights](agents/RIGHTS.md).
