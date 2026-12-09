# Tasks

## 1. Standalone tool setup

- [x] 1.1 Create `tools/wordpress_migration/` with a module CLI and tests. Verify `python -m tools.wordpress_migration --help` works and a fresh CMS starts and migrates with no tool, WordPress variables or job schema.
- [x] 1.2 Declare `beautifulsoup4` and `requests` in a non-default tool dependency group and run `make lock`. Verify the group's installation, pytest discovery of the tool tests and deprecation checks without adding a CMS runtime dependency on the tool.
- [x] 1.3 Read the three WordPress variables only in CLI operations that contact WordPress. Test the default URL, missing credentials for fetch/live verification, and successful offline load/verify without them; document the job-only environment example.
- [x] 1.4 Ignore private job settings, scratch snapshots and local exports. Verify with `git check-ignore` and document where retained handoffs go instead.
- [x] 1.5 Document the same-revision job invocation and local Make wrappers in `docs/development.md`. Verify CLI help and the documented working directory, CMS settings and import path in a clean checkout.

## 2. Job-owned working records

- [x] 2.1 Store source payload, kind/ID, status, title, latest accepted version, last applied version/revision, target and outstanding reasons. Test uniqueness by kind/ID, a legacy ID different from the CMS ID, and a deleted target leaving its record intact.
- [x] 2.2 Keep working records restricted to the job role with no Wagtail admin routes. Verify private payloads cannot be accessed from the CMS and its web role need not read the job schema.
- [x] 2.3 Provision and version the isolated PostgreSQL schema on the same connection used for CMS writes. Test repeat setup, dry-run/verify without implicit DDL and atomic rollback of a CMS write and its marker. Verify CMS `migrate` does not create the schema and `make check-migrations` passes.
- [x] 2.4 Test version acceptance for posts and undated terms/users: older replay, equal-time differing content, reordered JSON keys, and an unchanged observation followed by an older snapshot. Confirm none overwrites the newest accepted payload.

## 3. Fetch

- [x] 3.1 Add an API-origin-only authenticated client with timeout and bounded retries. Test missing credentials before any request, a 429, a timeout, a rejected off-origin redirect and no secrets in logs.
- [x] 3.2 Fetch `publish,future,draft,pending,private,trash,fwpzapped` with edit access in bounded, reconciled UTC windows or ID batches. Test 101 posts at one timestamp, an edit during pagination, overlap and a failed window that does not advance the checkpoint.
- [x] 3.3 Fetch categories, tags, groups, users and media metadata in full, and topics when the route answers; verify with tests including a 404 topic route recorded in the manifest
- [x] 3.4 Fetch used media, size variants, `srcset`, unmatched approved uploads and author photos with a separate credential-free downloader. Test permitted and rejected redirects, restricted files, a failed download and checksum-verified reuse.
- [x] 3.5 Stage and validate private snapshots; publish the completion manifest last. Test interrupted/corrupt files, retry, explicit missing-file entries, and absence of credentials and post passwords from files, logs and reports while preserving the protected flag.
- [x] 3.6 Build the `--sample` buckets and `sample-ids.txt`; verify `--ids-file` reproduces the IDs and that multi-site, CJK, announcements and old content-type categories are represented as source cases.
- [x] 3.7 Wire `fetch` to `make wp-fetch`; verify `make wp-fetch ARGS="--sample"` writes a completed snapshot locally without a target database connection.

## 4. Load terms, authors and media

- [x] 4.1 Resolve only the five placement categories by ID and slug. Test multiple placements, same-number/different-slug conflicts, seeded snippets, and raw-only topics and legacy content categories with their original assignments.
- [x] 4.2 Load tags and groups with their source fields and valid parent links. Test duplicate names with distinct slugs, valid nesting, absent parents, cycles, conflicting CMS identities and repeat loads.
- [x] 4.3 Load used images, documents and author photos with retryable storage keys. Verify deduplication across posts, library alt-text, a missing or restricted file, and restarting between storage and database commit without an orphan or duplicate.
- [x] 4.4 Create bylines by source user ID only for users of imported articles. Test distinct authors sharing name/email, slug collisions, missing optional photo/job title, automatic account linking and authors discovered after an earlier load.

## 5. Body conversion

- [x] 5.1 Convert rendered HTML using the Wagtail 8.1 formats in `design.md`. Test headings, supported image alignments, empty vs absent alt-text, captions, centred/linked images and supported/unsupported video with the network disabled.
- [x] 5.2 Import rectangular text tables as table blocks. Test row and column headers, captions and adjacent tables through editor save and render; keep linked, formatted and merged cells in safe HTML.
- [x] 5.3 Check semantic round-trips and count HTML fallbacks by reason. Test a stripped button class, a styled span, harmless attribute reordering and unsafe markup held outside preview.
- [x] 5.4 Rewrite available uploads to CMS references. Verify the text, links, meaningful attributes and per-use alt-text against the source, including an unresolved safe URL and a dropped sentence that holds the article.

## 6. Load posts

- [x] 6.1 Create articles under `get_blog_index()` with the fields and status mapping in the spec. Test sticky vs Announcements, an old Webinar imported as an article, backdated publication dates, successful scheduled publication and pending later published.
- [x] 6.2 Assign and validate slugs. Test encoded Chinese and Japanese paths, valid Unicode and ASCII, malformed/double encoding, empty or overlong slugs, duplicate titles and an occupied `wp-<id>` fallback. Verify the published old/new path report and stable replay.
- [x] 6.3 Apply only the latest accepted version; check the editor revision before updates. Test identical replay, an older forced load, a newer editor conflict resolved later with the same input, and retry of failed work on an unchanged post. A deleted target must not be recreated silently.
- [x] 6.4 Serialize loads and commit each CMS object with its applied marker. Verify one broken object does not stop others, concurrent writers cannot duplicate objects, and `--dry-run` writes no database rows, revisions, renditions or stored files.
- [x] 6.5 Wire CLI `load`, `--report` JSON and `make wp-load`. Check counts, per-ID reasons and severity against a fixture with applied, intentionally excluded, conflicted and failed objects; omit private values.
- [x] 6.6 Preserve site placement and group/tag order on the saved revision. Test an unassigned draft, absent and unresolved bylines, an ordered multi-group post, empty lists, missing terms and a missing first group that would change the label. Verify repaired dependencies do not overwrite editor changes.
- [x] 6.7 Apply publication holds and explicit withdrawals. Test a protected published post, blank title, year-0001 fallback, two bad dates, elapsed schedule and live-to-private/trash with a later editorial revision. Verify no live or scheduled copy remains and no article is deleted due to absence.

## 7. Verify

- [x] 7.1 Wire CLI `verify` and `make wp-verify`. Check per-ID relationships, visibility, media and conversion against manifest scope. Test swapped placements despite equal totals, scoped samples/ID/since runs, and full `--against-wordpress` detecting a deletion without applying it.
- [x] 7.2 Assemble a reviewed consumer ID inventory with kind, number, expected slug and known exceptions. Test MAAS tag 1304 mapping to a different CMS number, an active missing or incorrect target, known deleted tags, wrong-kind 1479 and an out-of-scope sample author. Verify warnings are listed and unresolved blockers exit non-zero.
- [x] 7.3 Implement `verify --export-dir` for the final restricted operator bundle. Test that an operator can verify checksums and locate raw-only, imported and deleted-target records and outcomes with standard tools alone. Simulate interruption and confirm the last complete export is still readable.
- [x] 7.4 Export the separate environment-specific consumer mapping and document ownership handoff. Verify a reader with only that mapping and CMS access can resolve `(tag, 1304)` to MAAS and select the expected posts. Check no private payloads, emails or secrets are included.

## 8. Local rehearsal and runbook

- [x] 8.1 Add `make wp-sample` (fetch sample, load, verify) and document the local rehearsal in `docs/development.md`, including resetting the database and re-running only the load; verify by running it end to end on a fresh local database
- [x] 8.2 Run the 500-post rehearsal, tune the harmless-attribute list from the HTML-reason counts, and record timings and counts in the pull request. Verify `make wp-verify` passes and a second load reports zero changes.
- [x] 8.3 Write and index `docs/runbooks/wordpress-blog-migration.md`: job permissions, access/retention, matching backups, catch-up, full final reconciliation, verified handoffs, sign-off and rollback. Check each invocation against CLI help. List optional cleanup separately, including precisely which job-owned resources may be removed after the rollback window.
- [x] 8.4 Rehearse tool independence on a disposable copy using a verified import: restart, open/edit/publish an article, display its media, check its placements and ordered tags, and compare legacy-filter post IDs with the tool idle and with its code, credentials and working tables unavailable. Document the same test for staging; verify the retained operator export remains readable in both states.

## 9. Integration check

- [x] 9.1 Run `make lint`, `make test` and `make check-migrations` and verify all pass

## Workflow follow-up

- Merge only after `blog-content-models` is merged.
- Coordinate the placement-only category examples in the seed and editor guide with the blog content models PR. Whether to restrict editor-created categories is a separate CMS decision.
- Website API compatibility, redirects and WordPress retirement are tracked in the [post-import follow-up](../../../docs/wordpress-blog-migration-follow-up.md).
- The production run is a separate operation following the runbook, after object storage (A4) is live.
- OpenSpec archival after review and merge is paperwork, not a prerequisite for a rehearsal, migration, handoff or normal CMS operation. Retiring the tool after sign-off and the rollback window is optional.
