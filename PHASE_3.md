# Phase 3 · Marketplace, photos and moderation

**Complete locally · 4 December 2026.** Independent review passed the corrected build on every Phase 3 exit check and found no remaining local blocker. The local upgrade preserved all nine existing tables. All 27 backend checks and 26 browser cases passed, including metadata removal, permanent upload discard, quota and signing limits, and moderator hide after a lost reply. The cutover audit found all 60 ready photos clean and zero pending uploads. Hosted GitHub Actions has not run. Phase 4 covers checkout and reconciliation. Phase 5 covers fulfilment and demo release.

Open the [marketplace](http://127.0.0.1:3000/marketplace) or [seller inventory](http://127.0.0.1:3000/seller/listings). The [corrected test report](/Users/guanyongong/OpenBot/Shared/CollectVault-Phase3-corrected-g8B53fad/LOCAL_RESULTS.md) identifies the 131 tested files and links to the backend, browser and upgrade evidence.

| Owner | Work | Evidence for acceptance |
| --- | --- | --- |
| API and Data Engineer | Listings, versions, photo validation and cleanup, moderator actions, migration and API export | Upgrade from Phase 2, preserve its data, reject stale versions, and record one audited hide. Exercise two sellers and a moderator using PostgreSQL. |
| Web Engineer | Public browse and detail, seller inventory and editor, moderator lookup and hide | At 360 and 1440 px, create a draft, submit a photo, publish, find the exact printing, edit, pause and hide it. Cover keyboard use, retries and errors. |
| Lead | Local private Supabase Storage, integration and regression checks | Confirm signed reads serve the verified photo, direct unauthenticated reads stay private and cleanup covers abandoned writes. Run earlier-phase checks on the integrated build. |
| Verifier | Independent review of the tested candidate | Report CV-05 and the visibility part of CV-09 against the source and observed results. |

Use the [implementation plan](IMPLEMENTATION_PLAN.md), [API contract](API_SPEC.md) and [media workflow](WORKFLOWS.md). The moderation/payment race belongs to Phase 4 once the checkout flow can acquire a hold.

## Local storage check · 4 December 2026

The local Supabase stack restarted with the existing data volume and the private photo bucket. Row counts and hashes matched before and after for 185 Auth users, 139 app accounts, 58 vault copies, two sets, five cards, six printings and 15 price observations. Both the API readiness check and the catalogue returned HTTP 200.

The gateway denied both the public URL and an anonymous authenticated-object request for a synthetic JPEG. A five-minute signed URL returned the original bytes. The check deleted its test object. A second `make services` run found the same private bucket. The photo cleanup worker ran repeated sweeps with zero deletion failures.

The [local test report](/Users/guanyongong/OpenBot/Shared/CollectVault-Phase3-review-cQ2cx0mQ/LOCAL_RESULTS.md) covers 19 backend tests and 22 browser cases, including earlier-phase regressions. Checks cover real Storage uploads and reads, conflicting edits, retries after interrupted replies, two sellers and moderator hide. Two browser cases use a simulated reservation. Live reservation handling begins in Phase 4.

The [pre-upgrade photo audit](/Users/guanyongong/OpenBot/Shared/CollectVault-Phase3-media-LuilJ45G/preupgrade-photo-audit.json) checked all 20 ready photos. Each stored JPEG matched its recorded hash and included no source EXIF, comment or other application metadata beyond the standard JFIF header. There were no pending uploads at the time of the check.

## Independent verdict · 4 December 2026

The Verifier reviewed the frozen corrected candidate read-only. All 131 file hashes matched manifest `05d6248a…cd6d`, and the API export and generated client matched their reported hashes. The first review had failed two checks. Both now pass.

| Check | Verdict | Basis |
| --- | --- | --- |
| Photo metadata (failed in first review) | Pass | Photos are re-encoded from pixels only. Private Storage served a signed JPEG without the source comment or EXIF, with correct orientation and transparency. |
| Late upload after discard (failed in first review) | Pass | A discard is recorded even for an upload the server has not seen. A later upload with that ID returns `409 UPLOAD_ID_REUSED`, including after an API restart. The editor keeps recovery until a confirmed 204. |
| Seller photo limits | Pass | Two API instances racing across two listings produced one 201 and one 409. Pending uploads count toward the limit. |
| Photo-link limits and `429` recovery | Pass, per API process | Each photo on a page counts. Removal and cleanup still work during the wait. The browser waits were injected. |
| Lost moderator hide reply | Pass | A real hide reached the API with its reply dropped. Refresh showed the listing hidden after one request. |
| Migration and carried-forward checks | Pass | Nine table counts and hashes unchanged. Seller ownership and versions, invalid images, private photo access, cleanup, marketplace visibility and moderator audit were rerun and passed. |

After the verdict the lead confirmed that the project files still match the reviewed manifest and that the running API serves the reviewed contract.

### Carried forward

None of these block Phase 3.

- **Before hosting.** The photo-link limit is counted per API process and shared by all visitors, so one busy visitor can cause `429` for everyone. Replace it with a shared per-caller limit. Hosted CI has not run.
- **Phase 5 recovery states.** The rate-limit messages on the public marketplace and listing pages have no browser test.
- **Seller cap.** The 40-photo cap counts photos on active and hidden listings, which a seller cannot remove. Ten listings of four photos fill it. This is the documented behavior. Revisit if sellers need more.
- **Evidence gaps.** The browser log does not itself show that the simulated-discard switch was off. The lead's run record states it was unset, and the backend tests show the same server behavior independently. The empty-database upgrade is the engineer's report and is not in the review packet.
- **Phase 4.** Live holds and the moderation/payment race. The two held-listing browser cases in this phase used a simulated hold.
