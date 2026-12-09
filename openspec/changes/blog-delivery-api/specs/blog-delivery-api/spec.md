# Spec Delta

## Purpose

Lets websites read live blog posts, terms and authors from the CMS through
a documented, read-only API whose responses do not depend on any
website's technology or on WordPress.

## ADDED Requirements

### Requirement: The blog API is part of the v3 API
The blog API SHALL be served under `/api/v3/blog/` and SHALL appear in the
v3 API's OpenAPI document. It SHALL accept only `GET` requests.

#### Scenario: Documented operations
- **WHEN** a client reads `/api/v3/openapi.json`
- **THEN** every blog operation is listed under `/api/v3/blog/`, with its
  parameters and response schema

#### Scenario: Write attempt
- **WHEN** a client sends `POST /api/v3/blog/posts/`
- **THEN** the response is `405 Method Not Allowed` and nothing changes

### Requirement: Only live, public posts are returned
The blog API SHALL return only posts that are live, not expired and have no
view restriction. Draft, future-scheduled, expired and restricted posts SHALL
NOT appear, regardless of session cookies or API tokens. Expired posts SHALL
be hidden immediately at their expiry time; scheduled posts SHALL appear once
Wagtail publishes them (charm scheduling is tracked outside this change).

#### Scenario: Draft hidden from everyone
- **GIVEN** a draft post with slug `kubeflow-draft`
- **WHEN** a signed-in administrator requests `/api/v3/blog/posts/kubeflow-draft/`
- **THEN** the response is `404 Not Found`

#### Scenario: Scheduled post appears when it goes live
- **GIVEN** a post scheduled to go live at 10:00 UTC
- **WHEN** a client lists posts at 09:59 and again after the post goes live
- **THEN** the post is absent from the first list and present in the second

### Requirement: Post listings are paginated and ordered
`/api/v3/blog/posts/` SHALL list posts newest first by publish date, then
by ID, newest first. It SHALL accept `limit` (default 20, at most 20) and
`offset` (default 0), and return the total in `count` with the page in
`items`.

#### Scenario: Second page
- **GIVEN** 30 matching posts
- **WHEN** a client requests `limit=16&offset=16`
- **THEN** `count` is 30 and `items` holds posts 17 to 30 in order

#### Scenario: Limit too high
- **WHEN** a client requests `limit=21`
- **THEN** the response is `400 Bad Request` as a problem document

#### Scenario: Offset past the end
- **GIVEN** 30 matching posts
- **WHEN** a client requests `offset=40`
- **THEN** `count` is 30 and `items` is empty

### Requirement: Posts are filtered by term, author, flag and date
The post operations SHALL accept scope filters: `category`, `tag` and `group`
(repeatable, a post matches if it has any value) and `tag_exclude`
(repeatable). Post listings (`/api/v3/blog/posts/`) SHALL also accept
`author`, `featured`, `exclude` (post IDs, repeatable), `after` (inclusive)
and `before` (exclusive) as UTC dates. All values except IDs, the flag and
dates SHALL be slugs. Filters SHALL combine with AND.

#### Scenario: Site scope
- **WHEN** a client lists posts with `category=canonical-blog&tag_exclude=not-ubuntu`
- **THEN** every item is in the category `canonical-blog` and none has the
  tag `not-ubuntu`

#### Scenario: Any of several tags
- **WHEN** a client lists posts with `tag=maas&tag=juju`
- **THEN** the items are the posts tagged `maas`, `juju` or both

#### Scenario: One month
- **WHEN** a client lists posts with `after=2026-11-01&before=2026-12-01`
- **THEN** every item has a publish date in November 2026 (UTC)

#### Scenario: Featured panel without duplicates
- **GIVEN** the newest three featured posts have IDs 3, 7 and 9
- **WHEN** a client lists posts with `exclude=3&exclude=7&exclude=9`
- **THEN** none of those posts is in the items

### Requirement: Unknown slugs never break a site
A filter that includes posts by a slug that does not exist SHALL match no
posts. An excluding filter with a slug that does not exist SHALL have no
effect. Neither case SHALL be an error.

#### Scenario: Deleted exclusion tag
- **GIVEN** an editor deleted the tag `langkr`
- **WHEN** a site lists posts with `category=canonical-blog&tag_exclude=langkr`
- **THEN** the response is `200 OK` with the same posts as without that filter

#### Scenario: Unknown category
- **WHEN** a client lists posts with `category=webinars`
- **THEN** the response is `200 OK` with `count` 0

### Requirement: Unknown parameters are rejected
A blog operation SHALL reject a query parameter it does not define, and a
value of the wrong type, with `422 Unprocessable Entity` naming the
parameter.

#### Scenario: Misspelt filter
- **WHEN** a client lists posts with `tags=maas`
- **THEN** the response is `422 Unprocessable Entity` naming `tags`

#### Scenario: Invalid date
- **WHEN** a client lists posts with `after=yesterday`
- **THEN** the response is `422 Unprocessable Entity` naming `after`

### Requirement: Post summaries have a fixed shape
Each listed post SHALL have `id`, `slug`, `title`, `excerpt`,
`publish_date`, `updated_at`, `featured`, `author`, `featured_image`,
`categories`, `groups` and `tags`. Text SHALL be plain text. Dates SHALL be
ISO 8601 in UTC. `author` and `featured_image` SHALL be `null` when unset.

#### Scenario: Post without an image
- **GIVEN** a live post with no featured image
- **WHEN** a client lists it
- **THEN** its `featured_image` is `null` and every other field is present

#### Scenario: Title with markup characters
- **GIVEN** a post titled `MAAS & <friends>`
- **WHEN** a client lists it
- **THEN** its `title` is the string `MAAS & <friends>`, not HTML-escaped

### Requirement: Terms keep their order and identity
Each category, group and tag in a response SHALL be `{slug, name}`.
`groups` and `tags` SHALL be in the order the editor set them, so the first
group is the post's first group.

#### Scenario: First group
- **GIVEN** a post whose groups are set as "Canonical announcements" then "AI"
- **WHEN** a client reads the post
- **THEN** `groups[0].slug` is `canonical-announcements`

### Requirement: Authors never expose private data
An author in a response SHALL have `slug`, `name`, `job_title`, `bio` and
`photo`. An author's email and linked account SHALL NOT appear in any
response.

#### Scenario: Author with an email
- **GIVEN** an author with the email `jane@example.com`
- **WHEN** a client requests `/api/v3/blog/authors/jane/`
- **THEN** the response has no email and no account field

### Requirement: Images carry their original file and size
An image in a response SHALL have an absolute `url` to the original file,
plus `width`, `height` and `alt`. The API SHALL NOT resize images. Websites
choose sizes.

#### Scenario: Featured image
- **GIVEN** a post whose featured image is 1280×720 with alt text "Racks"
- **WHEN** a client reads the post
- **THEN** `featured_image` has an absolute `url`, `width` 1280, `height`
  720 and `alt` "Racks"

### Requirement: Bodies are available as HTML
A single post SHALL include `body_html`: the body rendered to HTML block by
block, with absolute URLs for files and images held by the CMS. A listing
SHALL include `body_html` only when `include=body` is requested.

#### Scenario: Body in a listing for a feed
- **WHEN** a client lists posts with `include=body&limit=12`
- **THEN** each item has `body_html`

#### Scenario: Listing without bodies
- **WHEN** a client lists posts without `include`
- **THEN** no item has `body_html`

#### Scenario: Image in the body
- **GIVEN** a post whose rich text contains a library image
- **WHEN** a client reads the post
- **THEN** the image's `src` in `body_html` is an absolute URL

### Requirement: Reading never writes
Serving any blog response SHALL NOT create, change or delete database rows
or files, including image renditions or embeds used in a body, and SHALL NOT
call external embed providers. Missing image renditions SHALL fall back to
the original image; missing embeds SHALL fall back to a plain link.

#### Scenario: First read after publishing
- **GIVEN** a post with a rich-text image was just published
- **WHEN** the post is read for the first time
- **THEN** no rendition file or row is created by that read

#### Scenario: Missing embed
- **GIVEN** a post whose rich text contains an embed not stored in the database
- **WHEN** the post is read
- **THEN** no embed provider is called, no embed row is created, and the
  body contains a plain link to the embed URL

### Requirement: A single post is found by slug within a scope
`/api/v3/blog/posts/{slug}/` SHALL return the post with its body,
`seo_title` and `search_description`. It SHALL accept the scope filters
(`category`, `tag`, `group`, `tag_exclude`). A post outside those filters
SHALL be not found.

#### Scenario: Post from another site
- **GIVEN** a post only in the category `ubuntu-tech-blog`
- **WHEN** a client requests it with `category=canonical-blog`
- **THEN** the response is `404 Not Found`

#### Scenario: Non-ASCII slug
- **GIVEN** a live post with the slug `ubuntu-日本語`
- **WHEN** a client requests its percent-encoded path
- **THEN** the post is returned

### Requirement: Related posts rank by shared tags
`/api/v3/blog/posts/{slug}/related/` SHALL return other posts within the
scope filters (`category`, `tag`, `group`, `tag_exclude`), ranked by the
number of tags shared with the post, then by publish date and ID, newest
first. It SHALL accept `limit` (default 4, at most 10). A post with no tags
SHALL have no related posts.

#### Scenario: Ranking
- **GIVEN** post A tags `maas, juju`; B has `maas, juju`; C has `juju` and is newer than B
- **WHEN** a client requests A's related posts
- **THEN** B comes before C and A is not included

#### Scenario: No shared tags
- **GIVEN** a post whose tags no other post uses
- **WHEN** a client requests its related posts
- **THEN** the response is an empty list

### Requirement: Sitemap entries list a scope's posts
`/api/v3/blog/sitemap/` SHALL return the `slug` and `updated_at` of every
post matching the scope filters (`category`, `tag`, `group`, `tag_exclude`),
newest first, in one unpaginated response. `updated_at` SHALL be the last
publication time, or the publish date for a post never republished.

#### Scenario: Site sitemap
- **WHEN** a client requests the sitemap with `category=canonical-blog`
- **THEN** the response has one entry for each live post in that category
  and nothing else

### Requirement: Terms and authors are looked up by slug
`/api/v3/blog/categories/{slug}/`, `/groups/{slug}/` and `/tags/{slug}/`
SHALL return `{slug, name, description}`. A group SHALL also have `parent`,
the parent's slug or `null`. `/authors/{slug}/` SHALL return the author. An
unknown slug SHALL be not found.

#### Scenario: Tag page
- **WHEN** a client requests `/api/v3/blog/tags/maas/`
- **THEN** the response is the tag's slug, name and description

#### Scenario: Missing author
- **WHEN** a client requests `/api/v3/blog/authors/nobody/`
- **THEN** the response is `404 Not Found`

### Requirement: Errors are problem documents
Every error from the blog API SHALL be an `application/problem+json`
document with `type`, `title`, `status` and `detail`.

#### Scenario: Missing post
- **WHEN** a client requests a slug that does not exist
- **THEN** the response is `404` with content type `application/problem+json`

### Requirement: Responses can be cached and revalidated
Successful blog responses SHALL be cacheable by shared caches for the
configured time (60 seconds by default). They SHALL carry an `ETag`, and a
request whose `If-None-Match` matches SHALL get `304 Not Modified` with no
body.

#### Scenario: Unchanged listing
- **GIVEN** a client holds a listing and its `ETag`
- **WHEN** it repeats the request with `If-None-Match` and nothing changed
- **THEN** the response is `304 Not Modified`

#### Scenario: Cache header
- **WHEN** a client lists posts
- **THEN** the response has `Cache-Control: public, max-age=60`

### Requirement: Response time does not grow with page size
A listing, single post, related list or sitemap SHALL use a fixed number of
database queries, whatever the number of posts, terms or authors involved.

#### Scenario: Larger page
- **WHEN** a client requests 20 posts, each with several groups and tags
- **THEN** the number of database queries is the same as for 2 posts

### Requirement: The published contract is checked
The blog operations in the OpenAPI document SHALL be compared against a
committed copy on every test run. A removed operation, removed field,
renamed field or changed type SHALL fail the check until the copy is
deliberately updated.

#### Scenario: Wagtail upgrade changes a field
- **GIVEN** an upgrade changes the type of `items[].publish_date`
- **WHEN** the tests run
- **THEN** the contract check fails and names the changed field
