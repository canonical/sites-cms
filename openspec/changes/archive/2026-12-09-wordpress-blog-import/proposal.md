# Proposal

## Why

Move WordPress blog content into the models from `blog-content-models`,
accounting for every source object even when it should not become a live
article. Editors will keep working in WordPress until cutover, so the
team must be able to rehearse the import and safely repeat it.

## What Changes

- A standalone operator tool in `tools/wordpress_migration/` in this repo.
  It uses the deployed CMS models to write ordinary Wagtail content. The
  CMS does not install or import the tool or run it during `migrate`.
- A restricted, indexed export for operators outside Wagtail, readable
  after the job finishes. Preserve source content and relationships;
  exclude credentials and replace post passwords with a protection flag.
  Separately export the verified legacy ID mapping for websites: tag 1304
  must still mean MAAS even if Wagtail assigns it a different database ID.
- A `fetch` subcommand that downloads posts, terms, users and media
  metadata into a snapshot folder, either everything, a fixed sample of
  about 500 posts, a list of IDs, or only what changed since a date.
- A `load` subcommand that reads a snapshot, tracks source and applied versions
  and creates or updates categories, groups, tags, authors, images,
  documents and articles. Import only the five placement categories;
  former article types such as Webinars stay in the archive. Finishing
  the same load twice creates no extra revisions or files.
- A `verify` subcommand that checks the snapshot's scope, actual
  article relationships and the legacy IDs used by websites. Distinguish
  intentional exclusions and warnings from issues that block cutover.
- Conversion of post bodies from WordPress HTML into the three body blocks,
  preserving alt-text, links and table headers. Safe markup that does
  not fit stays in HTML; unsafe content stays in the restricted archive.
- Eligible published posts become live and future posts stay scheduled.
  Hold protected posts and posts without a destination or trustworthy
  content as drafts. Drafts and private posts stay non-public. Pending,
  retired (`fwpzapped`) and trashed posts create no new pages; explicit
  withdrawals also take any existing imported page offline.
- Pending posts (2,601) are not a review queue: the team publishes its
  own posts, and almost all pending posts are feed items pulled in by
  FeedWordPress. None become blog posts.
- Track the newest source seen separately from what was applied. Keep CMS
  edits on conflict, retry unfinished work and never replay older input.
- Tool-only environment variables `WORDPRESS_API_URL`, `WORDPRESS_USERNAME`
  and `WORDPRESS_APPLICATION_PASSWORD` for operations that contact WordPress.
- A runbook for production, handoff and optional cleanup. Once verified,
  content and active website filters work whether the tool stays or goes;
  archiving the OpenSpec change has no operational effect.

Not in this change: the delivery API, translating hardcoded WordPress IDs
for the websites, redirects for old image URLs, other WordPress post types
(events, webinars and so on), and WordPress revision history. See the
[post-import follow-up](../../../docs/wordpress-blog-migration-follow-up.md).

## Capabilities

### New Capabilities

- `wordpress-import`: fetching from WordPress, loading into the blog
  models, the rules for mapping statuses, bodies, media and authors,
  repeat runs, and the verification report.
- `wordpress-archive`: retained source records and outcomes for operators,
  plus a separate mapping usable without access to the private archive.

### Modified Capabilities

None. The importer writes through the behaviour defined by `blog-posts`,
`blog-taxonomy` and `blog-authors` without changing it.

## Impact

- Depends on `blog-content-models` being merged first.
- Coordinate its `articles` seed category and editor guide with the
  placement-only rule. This import policy does not restrict which new
  categories editors can create in the CMS.
- The tool, its tests and hand-made fixtures live together. Migration-only
  dependencies have their own dependency group. Document the job's inputs
  and Make targets; there are no new CMS settings, admin routes, or fields
  on content models. Retry state lives in job-owned PostgreSQL tables.
- `.gitignore`: the default snapshot folder, because snapshots hold drafts,
  private posts and author emails.
- `docs/runbooks/`: "Migrate blogs from WordPress".
- The production run (not this change) needs object storage for uploads
  (task A4) and a way to run commands on the unit.
