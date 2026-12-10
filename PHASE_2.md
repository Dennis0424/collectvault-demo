# Phase 2 · Catalogue, reference prices and private vault

**Complete locally · 4 December 2026.** Independent review passed all Phase 2 checks for catalogue search, private vault management, dated MYR demo pricing and recovery after an uncertain save. The database upgrade preserved existing accounts and reimporting the fixture preserved printing IDs and prices. All 12 backend checks and 10 browser cases passed, including keyboard use at 360 px and 1440 px. Hosted GitHub Actions has not run.

Open the [catalogue](http://127.0.0.1:3000/catalog) or the [vault](http://127.0.0.1:3000/vault). The [local test report](/Users/guanyongong/OpenBot/Shared/CollectVault-Phase2-identity-u_bcmufw/LOCAL_RESULTS.md) identifies the tested files and links to the browser and database evidence.

The first complete journey is a guest finding a specific Pokémon printing, checking its dated demo prices, then signing in to save a physical copy. Adding, editing or removing a copy must update that member’s vault and totals.

| Owner | Work | Handoff |
| --- | --- | --- |
| API and Data Engineer | Migrate the private schema from the existing accounts revision. Import the versioned catalogue fixture. Implement the public catalogue and pricing reads and the member vault endpoints in backend/. | Deterministic OpenAPI export, repeatable import command and observed database/API results. |
| Web Engineer | Implement /catalog, /catalog/variants/[id] and /vault in frontend/. Connect them to the existing entry and account flows. | Generated client, production build and browser evidence at 360 and 1440 px. |
| Lead | Integrate the import, migration, web and API on the local stack. Update CI and the run instructions. | A running demo, a reproducible candidate and evidence against the checks below. |
| Verifier | Independently review the integrated candidate, migration and membership boundaries. | Pass, fail or unverified for each Phase 2 check. |

## Acceptance checks

- **Import and CV-01 catalogue.** Two imports of the same fixture preserve printing IDs and observation counts. A guest can search by card name, set and collector number, filter by set, and open the intended finish and printing. Empty results and invalid filters have a recovery path.
- **CV-02 privacy.** Guests can browse. Signed-in members see only their own copies and notes. Verify the access rules with two synthetic members, including sign-out and account switching.
- **CV-03 vault.** Save two distinct copies of one printing. Edit and remove a copy, refreshing holdings and summary after each change. Keep unknown cost distinct from RM 0. Show counts alongside the known-cost total and the estimate.
- **CV-04 reference pricing.** Identify condition, MYR, source and UTC observation date. Only the most recent matching observation no more than 30 days old counts towards the estimate. Cover the inclusive 30-day boundary, older, future and missing observations, and a different condition. When nothing qualifies, the estimate is absent.

The [API contract](API_SPEC.md), [database rules](DATABASE.md) and [implementation sequence](IMPLEMENTATION_PLAN.md) govern both assignments. The Phase 2 checks cover catalogue and vault. Marketplace and order criteria belong to their scheduled phases.
