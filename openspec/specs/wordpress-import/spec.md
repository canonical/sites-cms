# wordpress-import Specification

## Purpose

Moves blog posts, their terms, authors and media from WordPress into the
CMS without losing information, in a way that can be rehearsed on a sample,
repeated safely and checked.

## Requirements

### Requirement: The migration runs only on operator request
Fetch, load and verify SHALL run as a standalone operator tool in the CMS
repository. Starting Wagtail, applying CMS schema migrations or editing a
page SHALL NOT start the tool or require its packages, working tables,
archive or WordPress credentials. The tool SHALL write ordinary CMS content.

#### Scenario: Fresh CMS installation
- **WHEN** an operator installs, migrates and starts the CMS without the
  migration tool or WordPress settings
- **THEN** the CMS starts and can create and edit an article without creating
  migration-tracking tables or contacting WordPress

### Requirement: Migration completion is independent of tool removal
Completion SHALL depend on the final reconciliation, resolution of blockers,
verified handoff and sign-off. Imported content and handed-off website filters
SHALL work with the tool present but idle or absent. Neither removing the
tool nor archiving the OpenSpec change SHALL activate, finish or reverse
the import. Revoking job access SHALL NOT revoke access needed by the CMS.

#### Scenario: Same result with and without the tool
- **GIVEN** a verified staging import and a handed-off legacy tag mapping
- **WHEN** Wagtail restarts first with the tool idle, then with its code,
  WordPress credentials and tracking tables unavailable
- **THEN** editors can open, edit and publish the article in both cases;
  media loads, categories and ordered tags survive, and the same legacy
  tag filter returns the same article IDs

### Requirement: Fetch writes a snapshot
Fetching SHALL download posts of every status, categories, tags, groups,
users and media metadata from the WordPress API into a snapshot folder,
along with the media files used by fetched posts and author photos. Topics
SHALL be fetched when the API offers them; otherwise the topic IDs on each
post are the only topic data, and the report says so. Loading SHALL need
only the snapshot, not WordPress.

#### Scenario: Every status is fetched
- **WHEN** all posts are fetched
- **THEN** the snapshot holds published, scheduled, draft, pending,
  private, trashed and retired posts

#### Scenario: Load without network
- **GIVEN** a snapshot fetched earlier
- **WHEN** it is loaded on a machine that cannot reach WordPress
- **THEN** the load completes

### Requirement: Only completed snapshots can be loaded
Fetch SHALL record its scope, time window, IDs, checksums and unavailable
files, and mark the snapshot complete only after reconciling its contents.
Load and verify SHALL reject incomplete or inconsistent snapshots before
using them. Resume SHALL validate existing files rather than treating a
filename as proof of success.

#### Scenario: Interrupted download
- **WHEN** a fetch stops halfway through an image and is resumed
- **THEN** the partial snapshot cannot be loaded, and the image is fetched
  again before the snapshot can pass its integrity check

#### Scenario: More than one page shares a modification time
- **WHEN** more than 100 posts share a modification time and another post
  changes during the fetch
- **THEN** all IDs at the boundary are accounted for without duplicates;
  a change beyond the completed window is eligible for the next fetch

### Requirement: Fetch scope can be limited
Fetching SHALL support all posts, a fixed sample, a list of post IDs, or
posts modified since a date. Terms, users and media metadata SHALL always
be fetched in full.

#### Scenario: Only recent changes
- **WHEN** posts modified since 1 December are fetched
- **THEN** the snapshot holds only posts modified on or after 1 December

### Requirement: The sample covers every kind of post
The sample SHALL hold about 500 posts with at least one post from every
bucket in the scenario below. The chosen IDs SHALL be saved so the same
sample can be fetched again.

#### Scenario: Buckets covered
- **WHEN** a sample is fetched
- **THEN** it holds posts on both ubuntu.com and canonical.com, on only one
  of them, Chinese, Japanese, announcements, webinars, events, community,
  featured, retired, draft, private, scheduled, pending and trashed
  posts, and posts with no featured image, many images, code, tables,
  embeds, Vanilla buttons, nested groups, the "Canonical" author, and
  empty slugs

#### Scenario: Sample is repeatable
- **WHEN** a sample is fetched twice using the saved ID list
- **THEN** both snapshots hold the same post IDs

### Requirement: Credentials stay out of files and output
WordPress credentials SHALL be read only from environment variables and
SHALL NOT be written to snapshots, logs, reports or raw records.

#### Scenario: Missing credentials
- **WHEN** fetching starts without WordPress credentials
- **THEN** it stops before any request and names the missing variable

#### Scenario: Download from a media host
- **WHEN** a post or redirect points to a file outside the WordPress API
- **THEN** only approved download locations are contacted and no WordPress
  credentials are sent; rejected URLs are reported without their secrets

#### Scenario: Password-protected post
- **WHEN** a protected post is fetched with edit access
- **THEN** the snapshot retains the protection flag but not the password;
  private content remains restricted and does not appear in logs or reports

### Requirement: Categories select article placement only
Loading SHALL use only these WordPress categories as CMS destinations:
4877 `ubuntu-tech-blog`, 4878 `canonical-blog`, 4879 `cn-blog`, 4880
`jp-blog` and 4881 `announcements`. Keep every matching placement; keep
other categories and their assignments only in the archive. Every imported
page is an article. Announcements SHALL NOT imply Featured; Featured comes
from the WordPress sticky flag.

#### Scenario: Article with two destinations and an old type
- **WHEN** a non-sticky post has Canonical blog, Announcements and Webinars
- **THEN** the article has the two placements, is not Featured, and the
  Webinars assignment is preserved only in the source record

#### Scenario: No destination
- **WHEN** an otherwise publishable post has no categories or only Events
- **THEN** it is held as an unassigned draft, its old categories are
  reported, and no site is chosen on the editor's behalf

### Requirement: Terms keep their slugs and hierarchy
Imported placement categories, groups and tags SHALL retain their source
names, slugs and descriptions. Groups SHALL keep valid parent links. Topics
SHALL remain raw records. Missing terms, conflicting identities and missing
or cyclic parents SHALL be reported by source ID; the importer SHALL NOT
invent terms or discard the source references.

#### Scenario: Nested group
- **WHEN** the groups "AI" and "Kubeflow" (parent "AI") are loaded
- **THEN** the CMS group "Kubeflow" has parent "AI"

#### Scenario: Same name, different slug
- **WHEN** two WordPress groups named "Networking" are loaded
- **THEN** two CMS groups exist with slugs `networking` and `networking-2`

#### Scenario: Broken parent chain
- **WHEN** a group references a missing parent or a parent that forms a cycle
- **THEN** the invalid link is not applied, the IDs are reported for repair,
  and unrelated groups still load

### Requirement: Authors are created for everyone who wrote a post
Loading SHALL create one author for each WordPress user who wrote at least
one imported page. Use the source user slug where valid and available;
copy name, bio, email, photo and any verified job title. Leave unavailable
optional fields blank. Preserve distinct bylines even when names or emails
match. An available photo SHALL be stored in the image library.

#### Scenario: Author linked on load
- **GIVEN** a CMS user with email `jane.doe@canonical.com`
- **WHEN** a post by the WordPress user with that email is loaded
- **THEN** the post's author is linked to that CMS user

#### Scenario: Missing byline versus unresolved user
- **WHEN** one post has no author and another names an absent user ID
- **THEN** neither gets a fabricated author or owner; both are reported,
  and the second can be repaired when that user becomes available

#### Scenario: Two accounts use the same display name and email
- **WHEN** posts by both WordPress users are imported
- **THEN** their bylines remain distinct even if both link to one CMS account

### Requirement: Statuses map to CMS states
On first load, statuses SHALL map as follows for articles that pass the
publication checks. An unknown status SHALL be reported and treated as
retired. A hold SHALL prevent both immediate and scheduled publication.

| WordPress | CMS |
|---|---|
| publish | live |
| future | scheduled to go live at the WordPress date |
| draft | draft |
| private | draft |
| pending, fwpzapped (retired), trash | raw record only |

#### Scenario: Pending post
- **WHEN** a pending post with no previous CMS page is loaded
- **THEN** only its raw record is stored and no blog post is created

#### Scenario: Pending post later published in WordPress
- **GIVEN** a pending post that was loaded as a raw record only
- **WHEN** a later snapshot has it with status publish
- **THEN** it is imported as a live blog post

#### Scenario: Scheduled post
- **WHEN** an eligible post scheduled for 1 January 2027 is loaded before then
- **THEN** it is a blog post that goes live on 1 January 2027

#### Scenario: Unknown status
- **WHEN** a post with status `archived` is first loaded
- **THEN** only its raw record is stored and the report lists it

### Requirement: Explicit withdrawals take effect on existing pages
A newer source that is private, draft, protected, pending, retired, trashed
or of unknown status SHALL take an imported page offline and cancel outstanding
publication. Preserve its CMS revisions and archive link. This visibility
rule SHALL take precedence over preserving live status on an editorial
conflict; it SHALL NOT overwrite the editor's content. Absence alone SHALL
NOT withdraw or delete a page.

#### Scenario: Edited live page is withdrawn
- **WHEN** a live article with an editor's newer draft is trashed in WordPress
- **THEN** the public copy is withdrawn, any scheduled publication is cancelled,
  and the editor's revision and source record are retained

#### Scenario: Protection is not a publishable status
- **WHEN** a password-protected WordPress post has status `publish`
- **THEN** the CMS copy is held as a non-public draft even with a valid placement

### Requirement: Post fields are copied
Loading SHALL copy title, slug, excerpt (as plain text), body, featured
image, author, publish date, sticky (as featured), placement categories,
groups and tags in source response order, Yoast title and search description.
For live posts, the first and last published dates SHALL be the WordPress
publish and modified dates when available.

#### Scenario: Backdated published post
- **WHEN** a post published in WordPress on 3 March 2021 and modified on
  5 May 2023 is loaded
- **THEN** its publish date is 3 March 2021 and its last published date is
  5 May 2023

#### Scenario: First group carries site metadata
- **WHEN** the site's source group order is `[2100, 4894]`
- **THEN** that order survives loading; if 2100 cannot be resolved, the
  article is held for review rather than published with 4894 as first group

#### Scenario: No groups or tags assigned
- **WHEN** the source has no groups or tags
- **THEN** the article has none and this alone does not prevent publication

### Requirement: Every imported post gets a slug
Loading SHALL keep valid slugs, decode percent-encoded UTF-8 once and
validate the result without transliteration. For an empty slug try the
title. For invalid, overlong or occupied results choose a stable unused
`wp-<id>` fallback, with a suffix if necessary. Report changed slugs and
the old and new paths for published posts; keep the original in the archive.

#### Scenario: Draft post without a slug
- **WHEN** a draft post titled "Ubuntu on Big Iron" with no slug is
  loaded and no post has the slug `ubuntu-on-big-iron`
- **THEN** its slug is `ubuntu-on-big-iron`

#### Scenario: Duplicate titles
- **WHEN** three draft posts titled "Ubuntu on Big Iron" with no slug are
  loaded
- **THEN** all three are imported, one with `ubuntu-on-big-iron` and two
  with `wp-<id>`, and the report lists them as possible duplicates

#### Scenario: Encoded Chinese or Japanese slug
- **WHEN** a post has slug `%E4%B8%AD%E6%96%87` or `%E6%97%A5%E6%9C%AC`
- **THEN** its available CMS slug is `中文` or `日本` respectively, and encoding
  the URL path once produces the original path up to percent-escape case

#### Scenario: Invalid encoding or decoded collision
- **WHEN** decoding fails, yields a slash, or yields another page's slug
- **THEN** the other page is untouched and repeated loads use the same fallback

### Requirement: Invalid dates fall back
A missing or unusable publish date (including year 0001) SHALL fall back
to a valid modified date and be reported. If neither date is trustworthy,
the post SHALL be held for review. A blank title or a `future` post with
no valid future go-live time SHALL also be held, never published by default.

#### Scenario: Year 0001
- **WHEN** a post dated 0001-01-01 and modified 2026-08-31 is loaded
- **THEN** its publish date is 2026-08-31

#### Scenario: Untitled article or elapsed schedule
- **WHEN** an article has no title or its WordPress schedule has already passed
- **THEN** the importer saves an unscheduled draft with a reason; if needed
  it uses a working title containing the source ID

### Requirement: Bodies are converted without losing content
Loading SHALL convert the rendered HTML body into rich text, table and HTML
blocks. Preserve visible text, meaningful layout and attributes, link
targets, captions, alt-text and table headers through an editor save. Safe
markup that cannot round-trip SHALL stay in HTML, except for mapped file
URLs. Unsafe markup SHALL remain only in the restricted archive; a materially
damaged or unsafe article SHALL be held and identified in the report.

#### Scenario: Plain article
- **WHEN** a post of paragraphs, h2 headings, lists and links is loaded
- **THEN** its body is rich text blocks only

#### Scenario: Vanilla button
- **WHEN** a post with `<a class="p-button--positive" ...>` is loaded
- **THEN** that markup is in an HTML block, unchanged

#### Scenario: Text check
- **WHEN** any post is loaded
- **THEN** its visible text after conversion matches the original, or the
  article is held and the report identifies the mismatch

#### Scenario: Layout, embeds and table semantics
- **WHEN** an article contains a centred image, a supported video and two
  adjacent tables, one with links in its cells
- **THEN** the alignment survives, the video is stored without contacting
  its provider during load, and both tables keep their boundaries, headers,
  captions and links when reopened in the editor

### Requirement: Images and files move into the CMS
Every available media item used by a loaded post SHALL have one CMS image
or document shared by all references, including WordPress size variants.
Preserve title and library alt-text for images and the alt-text of each use,
including explicitly empty alt-text. Unused media metadata SHALL stay in the
archive. Unavailable files SHALL be reported without inventing replacements
or making restricted files public.

#### Scenario: Image in body
- **WHEN** a post whose body shows an image from `wp-content/uploads` is
  loaded
- **THEN** the image is in the image library and the body refers to it, not
  to admin.insights.ubuntu.com

#### Scenario: Image used twice
- **WHEN** two posts use one image, one with `alt=""` and one with a caption
  and nonempty alt-text
- **THEN** the library holds one copy and each use keeps its own alt-text
  and caption

#### Scenario: Missing file
- **WHEN** a post refers to an upload that WordPress cannot serve
- **THEN** a missing featured image or author photo stays unset; for a
  missing body file keep its safe link and label or alt-text. The report
  identifies the dependency so it can be retried

### Requirement: Loading is repeatable
Replaying a completed, successfully applied version SHALL create no records,
revisions or files. Only a newer accepted source version may replace source
content. Equal timestamps with differing payloads SHALL be reported as a
conflict. Unfinished applications and repaired dependencies SHALL remain
retryable without needing a change to the WordPress post itself.

#### Scenario: Second run
- **WHEN** the same successfully applied snapshot is loaded again
- **THEN** the second run reports zero created and zero updated

#### Scenario: Repaired dependency
- **WHEN** the next completed snapshot supplies an image that was missing for
  an unchanged article
- **THEN** the outstanding reference can be repaired without duplicating
  the article or overwriting CMS edits

### Requirement: CMS edits are not overwritten
Loading SHALL preserve a blog post's editorial changes and report a conflict
when a newer source would overwrite them, unless explicitly forced. Required
withdrawals and publication holds SHALL still take effect.

#### Scenario: Edited post
- **GIVEN** an imported post an editor has since changed in the CMS
- **WHEN** a newer version from WordPress is loaded
- **THEN** the editor's content remains unchanged and the report lists the
  conflicting WordPress version as not applied

#### Scenario: Forced
- **WHEN** the same conflicted load is explicitly forced
- **THEN** the latest accepted WordPress content is applied as a new revision;
  force does not replay an older source or bypass publication holds

### Requirement: One bad post does not stop a run
A failure on one object SHALL be reported with its WordPress ID and error
and SHALL NOT stop the rest of the load.

#### Scenario: Broken post
- **WHEN** a snapshot with one post that fails to convert is loaded
- **THEN** every other post is loaded and the report lists the failure

#### Scenario: Two operators load at the same time
- **WHEN** a second load starts while one is applying changes
- **THEN** only one writes at a time; retrying after interruption does not
  duplicate pages, revisions or stored files

### Requirement: Dry run
Loading SHALL have a dry-run mode that reports what would be created,
updated and skipped without writing to the CMS database or media storage.

#### Scenario: Dry run on production
- **WHEN** a load is run as a dry run
- **THEN** the database, revisions and file storage are unchanged and the
  report shows the would-be counts

### Requirement: Verification report
Verification SHALL reconcile the manifest's scope by source ID, status and
outcome. Check counts and actual destinations, first group, ordered terms,
bylines, visibility, conversions and media references. List intentional
exclusions, warnings and blockers separately with kind, ID and reason.
Unresolved blockers SHALL give a non-zero exit. Only a full snapshot compared
with WordPress may be used to identify source-wide additions or deletions.

#### Scenario: Clean sample
- **WHEN** a sample is loaded and verified
- **THEN** the expected objects and relationships match, posts outside the
  sample are not reported as missing, and verification succeeds

#### Scenario: Post deleted in WordPress
- **GIVEN** a post that was loaded and later deleted in WordPress
- **WHEN** verification compares a full snapshot against all WordPress IDs
- **THEN** the post is listed as missing from WordPress and nothing is
  deleted from the CMS

#### Scenario: Counts match but a destination is wrong
- **WHEN** two published posts have their placements swapped
- **THEN** verification fails and identifies both posts and their expected
  and actual placements

### Requirement: Verify legacy IDs used by websites
Verification SHALL check a reviewed inventory by WordPress kind, exact number
and expected slug. In-scope missing or misdirected active IDs SHALL block
cutover. Documented obsolete and wrong-kind references SHALL be reported as
known exceptions without creating terms. A scoped rehearsal SHALL distinguish
items it did not exercise from items it found to be wrong.

#### Scenario: A valid tag, a deleted tag and a wrong-kind reference
- **WHEN** verification checks tag 1304 (`maas`), known deleted tag 3599 and
  the known use of group 1479 as a tag
- **THEN** 1304 must resolve to the MAAS tag; the latter two are reported
  separately and neither is silently substituted or manufactured
