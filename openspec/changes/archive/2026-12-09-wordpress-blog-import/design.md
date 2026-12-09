# Design

## Context

`blog-content-models` provides the blog page, terms, authors and the
three-block body. Facts from the authenticated WordPress API (2026-11-26):

| Status | Count | Notes |
|---|---|---|
| publish | 5,446 | |
| future | 1 | |
| draft | 171 | |
| pending | 2,601 | Not a review queue: almost all are FeedWordPress feed items; see "Pending posts" below |
| private | 19 | |
| trash | 23 | |
| fwpzapped ("Retired") | 2,583 | From the FeedWordPress plugin. 100 of 100 sampled have an empty body; most from 2016 and 2017 |

- `status=any` returns 8,238 and leaves out trash and fwpzapped, so every
  status must be listed explicitly.
- `context=edit` returns both the editor source and the rendered HTML, and
  user emails. The configured account is an administrator.
- 9,687 media items, 390 users, 1,965 tags, 83 groups, 10 categories. The
  `/topic` route returns 404 even though posts carry topic IDs.
- The API is slow and sometimes hangs (a `/group` call never returned).
- Django does not read `.env`; only the Makefile does (`-include .env` and
  `export`). Make keeps quote characters in values, so values must not be
  quoted.
- Wagtail already depends on `beautifulsoup4` and `requests`.

## Goals / Non-Goals

**Goals:**

- Account for every source object. Keep original content even when only a
  subset belongs in the CMS; retain protection state, not passwords.
- The same commands serve a 500-post local rehearsal and the full
  production run.
- Re-running is always safe.

**Non-Goals:**

- Keeping WordPress and the CMS in sync both ways.
- Migrating WordPress revisions, comments or other post types.
- Redirects or a compatibility API for the websites. Raw records make them
  possible later.
- Speed beyond "finishes in a working day" on production.

## Decisions

### One operator tool in this repo

Keep the CLI, tests and synthetic fixtures in `tools/wordpress_migration/`.
The entry point is `python -m tools.wordpress_migration` from the repo root,
with subcommands `fetch`, `load` and `verify`. Nothing in `sites_cms/` imports
it. There is no `INSTALLED_APPS` entry, CMS schema migration, admin view,
startup hook, public write API or background synchronisation job.

Run the job from the same code revision and dependency lock as the target
CMS. `fetch` only needs WordPress access and a private snapshot location.
`load` starts Django with the target's settings and uses Wagtail's models,
revision/publish operations and media storage. `verify` uses read access;
only the optional live comparison also reads WordPress. The web process
does not need the job's secrets, tables, files or presence on disk.

An installed Django app would make sense for a lasting archive UI, but
operators want to inspect exported records outside Wagtail. A separate repo
would add release coordination for code that must match the CMS models.

### Two steps: fetch to a folder, then load from it

```
 WordPress API --fetch--> private snapshot --load--> Wagtail content and media
                                 |                          |
                                 +--------- verify ---------+
                                               |
                                     report and handoff exports
```

Fetching is slow and depends on WordPress; loading is where the bugs will
be. Separating them means a local developer fetches the sample once, then
resets the database and loads it as often as needed, offline. On
production the same split lets the fetch run before the load window.

Alternative: fetch and load in one pass (as in the earlier prototype).
Rejected: every retry hits WordPress, and a crash mid-run mixes the two
kinds of failure.

Snapshot layout (default `.wordpress-snapshot/`, in `.gitignore`):

```
manifest.json          scope, API URL, UTC window, IDs, counts, file checksums and missing files
posts/<id>.json        one file per post, context=edit
categories.json  tags.json  groups.json  topics.json  users.json  media.json
files/media/<id>/<name>       files used by fetched posts
files/authors/<id>/<name>     author photos
```

Build in a private staging directory. Write the completion manifest last,
after reconciling IDs, checksums and explicit missing-file entries. Reject
incomplete or corrupt snapshots before loading or verifying. Reuse a file
only if its source version and checksum match. A changed file or a partial
download is fetched again. Never replace a completed snapshot in place.

Strip credentials before writing to disk; replace a nonempty post password
with a protection flag. Keep original content and author emails restricted
in the snapshot and archive. Reports contain IDs and reasons, not private
payloads, emails, secret URL parameters or passwords. Never commit snapshots.

### Fetching

- Use an authenticated session only for the configured HTTPS API origin;
  refuse off-origin redirects. Use a separate unauthenticated session for
  approved public upload and avatar hosts. Validate URLs and redirect
  destinations, impose time and size limits, and report rejected downloads.
  Retry timeouts, 429 and transient 5xx responses with bounded backoff.
- Posts: `status=publish,future,draft,pending,private,trash,fwpzapped`,
  `context=edit`, 100 per page. Fix the upper UTC boundary before paging.
  Within a bounded modification window, enumerate IDs in ID order across
  all pages; never advance the cursor from a page's last timestamp alone.
  Fetch by ID in batches and reconcile with a second enumeration. Retry
  unstable windows, or fail incomplete; overlapping the next window and
  deduplicating by ID/version covers boundary edits. Advance the checkpoint
  only for completed windows. Final full reconciliation uses read-only WP.
- Terms, users and media metadata are always fetched in full; they are
  small. Topics are fetched if the route answers.
- The source is intermittently degraded (seen in rehearsal, 2026-11-30):
  whole responses arrive without the `group`/`topic` taxonomies and event
  fields, `/group` can answer 404, and uploads that exist can answer 404.
  Retry such responses; a full post or media page without `group` and
  `topic` is incomplete, and a required term route answering 404 fails the
  fetch. Only topics may be absent. Downloads retry 404 a few times.
  Verification blocks on any archived post or media without them.
- Files: the featured image, every `wp-image-<id>` class, and every
  `wp-content/uploads` URL in a body, matched against media `source_url`
  and size variants (including `srcset`). Fetch unmatched uploads only from
  approved locations and identify them by source URL and checksum. A file
  that cannot be safely stored/served with its original access restrictions
  stays unresolved; do not copy it into a public library as a fallback.
- `--sample` builds the sample from API queries, one per bucket in the spec
  (category, sticky, status, `search=p-button`, and so on), newest first,
  without duplicates, and writes the IDs to the manifest and to
  `sample-ids.txt`. `--ids-file` reuses a list.

### Loading order and transactions

Accept source records first, including those with no CMS destination. Load
placement categories, groups (parents in a second pass), tags, used media
and author photos, then bylines and articles. Use a single-writer lock for
loads. A CMS object and its applied-version marker commit in one transaction;
a failure leaves the raw record available for retry without stopping other
objects. Recheck the page revision under lock before replacing editor work.

Database transactions do not roll back file storage. Stage uploads with a
retryable identity (source and checksum); reuse verified bytes after a crash
and clean unreferenced staged files. Dry-run computes actions without saving
models, revisions, images, renditions or documents. Reports can be written
when requested. Do not rely on a rolled-back database transaction as dry-run.

### Job-owned PostgreSQL tracking

Use durable working tables in a dedicated schema in the **same target
PostgreSQL database**, so an object and its applied marker can commit on
the same Django connection inside `transaction.atomic()`. The job provisions
and checks its versioned schema explicitly before a real load; dry-run and
verify never create it. Do not use session-temporary tables, a second
database connection for markers, or Django's migration graph. A dedicated
job role owns the schema. Use schema-qualified table names; the web role,
CMS models and website queries do not need access or references to it.

```
Working record (one per source kind and ID, per target database)
  kind            post | category | tag | group | topic | user | media
  wp_id           integer          unique together with kind
  status, title   used in the restricted operator index
  modified_gmt    nullable; not supplied by standard term and user endpoints
  payload         source JSON, except credentials and password values
  source_version  latest accepted modification time or snapshot window; payload digest
  target_model + target_pk   CMS model label and ID, nullable; checked on verification
  applied_version           source version last applied successfully
  imported_revision_id      for posts: the revision the load created
  outcome, reason           raw only, held, applied, conflicted or failed; unresolved IDs/files
```

Content models get no WordPress fields (AGENTS.md). Resolve a target using
the recorded model and ID, not a cascading relationship. A deleted target
is reported missing and the source survives. Never reuse a target by CMS
number: `(tag, 1304)` can point to CMS tag 27. On a first load into a seeded
CMS, match an existing snippet only when its kind and stable slug identify
the intended object unambiguously and no other source record owns it. If
identity or existing content conflicts, report it instead of overwriting.
Do not adopt an unrelated page by slug or recreate an editor-deleted page.

### Operator export and website mapping

At final verification, `verify --export-dir <private-dir>` writes a versioned
handoff for the target environment. Include the snapshot identifier, target
identity, verification time, schema version, counts and checksums. Export the
latest accepted record for **every kind and ID**, including raw-only records
and outstanding outcomes, with a JSON index pointing to the source files.
Include the final redacted report. The index records each target or reason
as of verification, not a promise that an editor will never delete a page.
Validate counts and checksums before marking the export complete. An
interrupted export must leave the previous complete one usable.

Retain the bundle at an access-controlled location outside the CMS and the
job's scratch directory. Document the owner, retention policy and how to
find an ID and inspect its JSON with standard tools. Test from a copy with
no import package, database or WordPress access. Treat raw markup as data.

Write a **separate** mapping for consumer handoff: environment and version,
source kind/ID, expected slug, CMS model and ID for verified active references.
Exclude raw payloads, private content and credentials. Validate it against
the consumer inventory, give it to the website or compatibility-layer owner,
and record receipt and a representative filter check. The receiving system
owns its copy and subsequent target changes. No live filter reads the job
schema, archive or a file inside the tool directory. Implementing the
delivery API and switching individual sites remain separate work.

### Repeat runs and CMS edits

| Situation | Action |
|---|---|
| First observation | Archive, then apply according to status and placement. Link the target only when known. |
| Older than newest accepted source | Ignore, even with `--force`. |
| Same version and payload, already applied | No content write, revision or duplicate file. |
| Same version, different payload | Report a source conflict; do not guess which is authoritative. |
| No source timestamp (terms/users) | Use the completed snapshot's observation window and a canonical JSON digest. Record the newest observation even if the payload is unchanged, so an older different snapshot cannot roll it back. |
| Newer accepted source, no CMS edit | Archive first; apply changes and advance the applied marker on success. |
| Newer accepted source, page has a later CMS revision | Keep that revision and archive the new source. Leave the application pending. An explicit `--force` can apply that same accepted version later. |
| Previous failure or missing dependency repaired | Retry the outstanding work against the newest accepted source. Recheck the editor revision; an unchanged post timestamp is not a reason to skip repair. |

`--force` resolves an editorial conflict; it cannot bypass source ordering,
password protection, a publication hold or a missing target identity.

### Destinations, groups and authors

The five allowed `(ID, slug)` pairs are in the import spec. Match both;
report a mismatch rather than routing a post to the wrong site. Keep the
intersection of each post's source categories with the five destinations.
Webinars, Events, Community and Articles are source metadata only. This
applies to WordPress **posts** with those categories, not other post types.
Keep `announcements` and the sticky flag independent. A post can have
several destinations and still has just one page under `get_blog_index()`.

Use the site's embedded group sequence as the reference for first group;
check it against the post's group IDs in rehearsal. Set ordered group and
tag child links in source order, never alphabetically. Empty lists are valid.
Report missing terms; keep valid links, but hold an article if a missing
first group would promote a different one. Check group ancestors before
setting parents; keep an invalid edge out and report it for repair.

Key authors by source user ID, not name or email. Copy user `name`, `slug`,
`description` (bio), `email` and an available `avatar_urls` photo. Use a
stable unused `wp-<id>` variant for an unusable author slug; never merge
bylines to resolve a collision. Leave job title blank unless the source
field is verified. Let `Author.save()` link an existing user by email. If
no byline is supplied, leave author and owner empty and warn. If a user ID
is supplied but missing, also record the unresolved ID for retry. Never
invent a CMS account or replace an existing owner during repair.

### Writing posts

- Start new pages non-live. Use `get_blog_index().add_child(instance=page)`,
  then `save_revision()`. For eligible published posts call
  `revision.publish()`, then set `first_published_at` and
  `last_published_at` to the WordPress dates with a queryset update.
  Scheduled posts: `go_live_at` set before publishing, which schedules it.
- Owner: the author's linked user, if any.
- Keep valid slugs. For encoded slugs decode UTF-8 once, strictly; validate
  the decoded value with the page field and check siblings, excluding the
  page itself. Do not transliterate or double-decode. For an empty slug try
  the original title. For invalid encoding, disallowed characters, length
  or collisions, choose `wp-<id>`, then a stable unused numeric suffix if
  needed. Reuse that assignment on retry. Record original and new paths;
  generating a URL encodes the stored Unicode once.
- Excerpt: rendered excerpt as plain text, without the trailing "[…]".
- Featured flag from `sticky`; SEO title and search description from
  `yoast_head_json`.
- Evaluate holds before publishing or scheduling. No placement, blank title,
  password protection, unsafe or materially damaged content means a draft
  with a reason. Use a working title such as `Untitled (WP 42)` only in a
  held draft. Use valid GMT dates, falling back from an unusable publish
  date to the modified date and reporting it. If neither is usable, hold
  the page; any required CMS placeholder date is not a source date. A
  `future` post without a trustworthy future schedule stays unscheduled.
- Re-evaluate visibility on updates: explicitly withdrawn or held pages
  must have no live copy or pending publication. Do this without replacing
  an editor's content revision. Never infer withdrawal from absence. When
  a raw-only status follows publication, keep the old page offline and
  linked for audit; do not create pages for initially raw-only posts.

### Pending posts

On first import pending posts are raw records only, like retired ones.

The team does not use pending: WordPress users publish their own posts,
and content is reviewed before it reaches WordPress. The data agrees.
Origin by GUID, all 2,601 pending posts (2026-11-26):

| GUID | Posts | What it is |
|---|---|---|
| FeedWordPress `?guid=<hash>` | 1,333 | Feed items, many fetched several times under `localhost`, `http:/` and `admin.insights` hosts |
| `upstract.com` | 674 | A general news aggregator, all from 2020, one author, 115 empty |
| Other blogs' URLs | 554 | Personal and team blogs |
| `ubuntu.com/security/notices` | 30 | Security notices |
| This site's own `?p=<id>` | 10 | 7 copies of this site's own feed; 3 written in WordPress |

2,599 have no slug (WordPress makes one only on publish), and 2,583 were
last modified by one bulk action on 2026-08-31, which also replaced their
original dates. The 730 syndicated posts that are published are the feed
items editors did approve.

If a pending post is later published in WordPress, the next load imports
it like any published post.

Alternatives: all pending as drafts (rejected: about 1,640 duplicates and
third-party news clutter the page tree); drafts for the about 958 left
after skipping aggregator items, empty posts and copies, with a "Never
published in WordPress" admin listing (rejected: five matching rules and
an extra listing for posts nobody is waiting on); a separate parent page
or a label field on the blog models (rejected by the team; a field would
also put WordPress data on a content model).

### Body conversion

Input is `content.rendered`, which already has shortcodes such as
`[embed_post]` expanded. It is parsed with BeautifulSoup. Each top-level
node becomes one of three blocks:

| Node | Block |
|---|---|
| `p`, `h2`-`h4`, `ul`, `ol`, `blockquote`, `hr`, with only `a href`, `strong`/`b`, `em`/`i`, `code`, `sup`, `sub`, `br` inside | Rich text (`h1` becomes `h2`; `h5`, `h6` become `h4`) |
| Image, image figure or WordPress caption wrapper | Rich text image if the format is supported and the presentation survives. Keep a simple caption as text after the image; otherwise keep the safe figure in HTML. |
| Supported YouTube iframe or embed figure | Rich text media embed using the video URL, if it preserves the player options. Do not contact the provider during load or offline verification. |
| Rectangular table with plain-text cells and simple headers | Table data with row/column headers and caption. Keep linked or formatted cells, merged cells and complex headers in safe HTML. |
| Other safe markup, including `pre`, buttons, centred or linked images | HTML, preserving meaningful markup except mapped file URLs. |
| Unsafe markup or provider | Do not put executable content into a page, including a draft preview. Keep the original in the archive and hold the article with a reason; a safe link can represent a video when faithful. |

**Wagtail 8.1 storage examples** (not the HTML sent to browsers):

```html
<embed embedtype="image" id="42" format="left" alt="Server rack" />
<embed embedtype="media" url="https://www.youtube.com/watch?v=VIDEO_ID" />
```

Use the CMS image ID. Lowercase tags/attributes, double-quote and escape
attribute values, and self-close embeds. The registered formats are `left`,
`right` and `fullwidth`: map `alignleft` and `alignright` directly. Use
`fullwidth` for an unaligned image only when it preserves the presentation.
`aligncenter`, significant sizing or an image acting as a link needs the
original safe HTML; `center` is not a Wagtail format. Preserve per-use
alt-text, including `alt=""`; only fall back to the library default if
alt-text is absent. Do not convert a caption into alt-text.

```json
{"data":[["Release","Status"],["24.04","Supported"]],"table_header_choice":"row","first_row_is_table_header":true,"first_col_is_header":false,"table_caption":"Ubuntu releases"}
```

Derive header settings from actual header cells, not from position alone.
Keep a first-column header as such. The default table renderer escapes
cell contents: passing an HTML link as cell text loses the link.

- Attributes and classes on a "rich text" node that are not on a short
  harmless list (for example `wp-block-heading`, `wp-block-list`, and
  `font-weight: 400` spans pasted from Google Docs) send the node to HTML.
  The report counts HTML blocks by reason, so the list is tuned on the
  sample, not guessed.
- Merge neighbouring rich text only when the result is equivalent. Never
  merge adjacent tables. Check fragments against a permitted set of safe
  markup, URLs and provider hosts before considering raw HTML (including
  in admin preview). Unknown or active markup is held for review.
- Run Wagtail's rich text cleaner with the blog's enabled features and
  check an editor round-trip. Attribute order and self-closing syntax can
  change harmlessly, while a button class can disappear with no cleaner
  warning. Compare meaning: text, significant classes/styles, links,
  alt-text, alignment, captions and header cells. Fall back to safe HTML
  on material changes; if still not faithful, hold the page and report it.
- Upload URLs in HTML blocks are rewritten to the CMS file's URL; rich text
  images refer to the image by ID.
- Compare visible text after normalising whitespace, preserving meaningful
  whitespace in code. Report differences per post and continue with others.

Alternatives: convert from the editor source (`content.raw`), whose block
comments make conversion easier for the 49% written in the block editor.
Rejected for now: half the posts have no block comments, shortcodes are not
expanded there, and two converters double the testing. The source stays in
the raw record if it is needed later.

### Media

Images become `CmsImage` with title and library alt-text (WordPress
`alt_text` maps to Wagtail's `description`, limited to 255 characters;
report overflow and keep the full original in the archive);
other files become `CmsDocument`. Each media item becomes one CMS object,
reused by every post through its raw record. Files are written through
Django's default storage, so they go to object storage once task A4 lands.

Missing featured images and photos stay unset. Preserve a safe reference
and its label or alt-text for a missing body file and record the reason.
Retry unresolved files even for unchanged posts. A live article still
relying on WordPress media needs repair or a documented exception before
WordPress is retired.

### Verification and sign-off

Reconcile the manifest's expected IDs in its scope (full, sample, ID list
or since), not the historical `status=any` total. For every article check
actual placements, group/tag order, byline, media, text and publication
state, including the absence of a live or scheduled copy on hold. For a
full comparison with WordPress, report IDs missing on either side; never
delete on that evidence alone.

Use a reviewed inventory of consumer references with kind, numeric ID,
expected slug and known exceptions. Verify active references against the
source-to-CMS lookup, including MAAS `(tag, 1304)`. Record obsolete tags
3599, 4138 and 4869 and the known mistaken tag use of group 1479. Never
manufacture a match. Full sign-off checks the whole inventory; a sample
reports anything out of scope as untested (e.g. an author without a sampled
post). This check does not implement the future website API.

Report status totals and per-ID outcomes: imported, intentionally raw only,
held, editor-conflicted, failed or unchanged. Distinguish expected absences
and warnings (e.g. a source without an author) from blockers: incomplete
coverage, a wrong active ID or destination, unsafe visibility, a failed
application, or an unresolved discrepancy affecting published content.
Exit non-zero for unresolved blockers; list reason, owner and disposition
for exceptions before sign-off. A visibility leak cannot be waived.

### Settings and commands

The CLI reads `WORDPRESS_API_URL` (default
`https://admin.insights.ubuntu.com/wp-json/wp/v2`), `WORDPRESS_USERNAME`
and `WORDPRESS_APPLICATION_PASSWORD` for `fetch` and `verify --against-wordpress`
only. Supply secrets to those processes, not to the deployed web service;
no WordPress variables in Django settings. Document the local, unquoted,
space-free application password form in the tool's configuration example.

Local Make wrappers: `make wp-fetch ARGS=...`, `make wp-load ARGS=...`,
`make wp-verify ARGS=...` and `make wp-sample`. They invoke the subcommands,
with the CMS package on `PYTHONPATH` and the target `DJANGO_SETTINGS_MODULE`
for load/verify. Keep any local file containing WordPress credentials private
and scoped to the job; do not rely on exporting it for every Make target.

Declare `beautifulsoup4` and `requests` in a non-default `wordpress-migration`
dependency group in `pyproject.toml`, then `make lock`. Install that group
for the job and its tests. The CMS may already have those libraries through
Wagtail; its production dependency list need not depend on the tool.

### Tests

Small hand-written fixtures under `tools/wordpress_migration/tests/fixtures/`, made
up rather than copied from WordPress, one per bucket that matters (draft
without a slug, pending, year 0001, retired, button markup, table, embed,
nested group). HTTP is replaced with a fake session,
so no test touches the network.

## Risks / Trade-offs

- [The API hangs or rate-limits] → Bounded retries and resumable fetch;
  accept only a reconciled snapshot, reusing verified files.
- [Too much ends up in HTML blocks] → The report counts HTML blocks by
  reason. The harmless list is tuned on the 500-post sample before
  production.
- [Rewritten file URLs in HTML blocks depend on where files are stored] →
  If storage moves after import, HTML blocks need a re-run of a URL rewrite.
  Rich text images and featured images are by ID and unaffected.
- [Search indexing makes the load slow] → Measured on the sample; Wagtail's
  `update_index` can be run afterwards instead if needed.
- [Someone wanted a pending post, such as one of the 3 written in
  WordPress] → Its raw record keeps the full post. A way to restore one
  from its record is not built in this change.
- [Emails of about 390 people in snapshots] → Snapshots are git-ignored and
  deleted after a run; the runbook says so.
- [Private posts become drafts and lose "visible to logged-in users"] → The
  raw record keeps the status; 19 posts are affected.

## Migration Plan

1. Merge `blog-content-models`, then this change. The job creates its own
   working tables on first real load, not on CMS deployment or startup.
2. Locally: `make wp-sample`; inspect; tune; repeat.
3. Staging: full fetch and load; time it; editors spot-check.
4. Production, after object storage (A4) is live: take a matching database
   and media backup and confirm it can be restored, then run
   `fetch`, `load --dry-run`, `load` and `verify --against-wordpress`.
5. Until cutover: `fetch --since <last completed window>` and
   load daily. Once WordPress is read-only, do a final full fetch, load
   and `verify --against-wordpress --export-dir <private-dir>`. Validate
   and hand over the exports, resolve blockers and sign off. The migration
   is complete here. Downstream work is in the
   [post-import follow-up](../../../docs/wordpress-blog-migration-follow-up.md).

Rollback uses the matching pre-run database and media backups; rehearse
the paired restore on staging. During catch-up, back up the job state with
the target database. Removing the tool is not a rollback.

Rehearse independence on a disposable staging copy: compare the same article,
media and legacy-ID results with the tool present but idle and with its
code, WordPress credentials and working schema unavailable. Restart the CMS,
edit/publish and verify actual post IDs for a consumer filter in both cases.
The receiving lookup and operator export must remain readable on their own.

After the agreed rollback window, operators may retire the CLI, revoke job
credentials, remove scratch files and drop only the job-owned schema under
the runbook. Retain the independent exports under their agreed policy. This
cleanup is optional; it does not publish content or enable a filter. Neither
leaving the tool installed nor archiving the OpenSpec change changes the CMS.

## Open Questions

- How to run commands on production units (charm action or shell). It does
  not change the commands, only the runbook.
