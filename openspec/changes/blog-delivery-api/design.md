# Design

## Context

See proposal.md for why. Facts that shape the approach (checked on
2026-12-08 unless stated):

- Wagtail 8.1 ships v3 API as a preview (django-ninja). v2 is planned for
  removal in Wagtail 9.0. Apps add routers to the shared v3 API with
  `api.add_router(...)`, as `wagtail.images` does.
- The native v3 `pages` list returns only base page fields, whatever the
  type. Its filters are exact matches on the page's own fields: there is no
  "has any of these tags", "not tag X" or date range. Anonymous page reads
  need a Wagtail `Site`. The CMS has none, and AGENTS.md says it has no
  public pages.
- Mounting the v3 API exposes Wagtail's own endpoints (pages, images,
  documents, snippets, sites) alongside our eight blog operations, with full
  write methods behind tokens. Anonymous callers can list images and
  documents.
- Rich-text images make their `width-800` rendition the first time a body
  is rendered (`wagtail/images/formats.py:44`), and rich-text embeds fetch
  and store oEmbed responses on first render. So a normal render during a
  read can write files and database rows and call external providers.
- The charm has no schedule that runs `publish_scheduled`. Scheduled posts
  stay unpublished until something runs it, and expired posts stay marked
  live until it runs.
- Websites call the CMS from their servers, inside the VPN. Browsers never
  call it.

## Goals / Non-Goals

**Goals:**

- One clean blog contract that any website stack can consume, documented
  by the OpenAPI document Wagtail already publishes.
- Reuse v3's building blocks so Wagtail improvements reach the blog API.

**Non-Goals:**

- Legacy WordPress response shapes (handled by `CmsBlogAPI`/`CmsBlogViews`
  in the external `canonicalwebteam.blog` package).
- Changing models or the authoring experience.
- Rendering any HTML page, RSS or sitemap XML in the CMS.
- Choosing the image storage backend.

## Decisions

### Mount inside Wagtail's v3 API

`wagtail.api.v3` is installed and mounted at `/api/v3/`. The `blog_api` app
adds its router at `/blog/` from `AppConfig.ready()`, as Wagtail's own apps
do. It reuses v3's `AllowAnonymous`, `WagtailLimitOffsetPagination`
(`WAGTAILAPI_LIMIT_MAX`, default 20) and problem-document error handlers.

Websites will eventually read all content through Wagtail, and the native
endpoints should do most of that work. Blog-only endpoints exist where native
v3 cannot serve a blog (see Context).

Alternative: our own `NinjaAPI` instance at `/api/blog/v1/`. This gives a
smaller surface and a version that belongs to us, but a separate API to
maintain beside v3. Rejected. The surface is acceptable behind the VPN, and
the contract check (below) protects the blog shapes from v3 changes.

### Query live, public posts directly; add no Site

The router queries `BlogPage.objects.live().public()`, not v3's page
queryset. Responses then do not depend on a Site, a session or a token. The
endpoints use `AllowAnonymous`, which resets `request.user`.

Adding a `Site` is left to the change that first reads pages through native
v3. That keeps AGENTS.md's "no public pages" true, and the preview-only
`blog/blog_page.html` template stays unreachable.

### Filters as a Ninja `FilterSchema`

| Parameter | Matches | Built as | Used on |
|---|---|---|---|
| `category`, `tag`, `group` | any of the slugs | `Exists` subquery on the link table | all post endpoints (`ScopeFilter`) |
| `tag_exclude` | none of the slugs | `~Exists` | all post endpoints (`ScopeFilter`) |
| `author` | author slug | field lookup | `/posts/` (`PostFilter`) |
| `featured` | flag | field lookup | `/posts/` (`PostFilter`) |
| `exclude` | not these post IDs | `~Q(pk__in=...)` | `/posts/` (`PostFilter`) |
| `after` / `before` | `publish_date` (UTC date), inclusive / exclusive | field lookup | `/posts/` (`PostFilter`) |

`ScopeFilter` carries only the term filters a website uses to define its
scope, so single-post, related-posts and sitemap operations do not expose
listing-only parameters. `PostFilter` subclasses `ScopeFilter` and adds the
listing filters.

`Exists` keeps listings free of joins that would duplicate rows. Slugs that
don't exist give empty sets without extra queries, which meets the
"unknown slugs never break a site" requirement.

Unknown query parameters are rejected with a 422 problem document, raised
by checking `request.GET` against the operation's declared parameters.
Ninja ignores extra parameters by default.

Related posts compute the post's tag IDs with
`BlogPageTag.objects.filter(page=post)`, not `post.tag_links`. Inside a
subquery, modelcluster's manager drops its page filter, and the prototype
ranked against every tag in the database because of it.

### Response schemas

Ninja `Schema` classes with static resolvers produce the shapes in the
spec. Listings prefetch categories, ordered group and tag links and select
the author, photo and featured image, for a fixed query count of about 6.
`include=body` replaces a separate feed endpoint, so feeds use the same
resource.

Image and file URLs are made absolute from the storage backend's URL when it
is absolute, and otherwise from `request.build_absolute_uri`. That works for
local disk today and for assets.ubuntu.com or S3 later without code changes.
`body_html` is the blocks' own rendering, with root-relative `src` and
`href` values made absolute.

### Renditions are made when a post is published; embeds are read-only

A `page_published` receiver creates the rich-text image renditions the body
uses. It does not fetch oEmbed providers (such as YouTube), so publishing —
including the WordPress import — never makes outbound HTTP requests.

Reads use a read-only rich-text rewriter:
- A missing image rendition (for example after an image is replaced, or on a
  post imported before this receiver existed) is not created during a read;
  the response uses the original image URL and dimensions instead.
- A stored `Embed` (saved when an editor inserts it or opens the post in the
  admin) renders its stored HTML; a missing embed falls back to a plain link
  rather than calling the embed provider.

This satisfies "reading never writes".

Alternative: a custom rich-text image handler that always outputs the
original. Rejected, because the editor's chosen format (left, right, full
width) should still produce a sized image.

### Caching and revalidation

`cache_control(public=True, max_age=BLOG_API_CACHE_SECONDS)` (60) and
Django's `condition`-style ETags computed from the response body, giving
`304` on a matching `If-None-Match`. There is no purge on publish; this
matches today's 1–60 minute behaviour.

### Contract check

`blog_api/tests/openapi-blog.json` holds the blog paths and schemas
extracted from `/api/v3/openapi.json`. A test regenerates the extract and
compares it field by field, failing on removed or renamed fields and type
changes. Adding a field fails too, until the copy is updated, so every
change is reviewed.

### Decision record

"Websites read CMS content through Wagtail's v3 API" is project-wide, so it
goes in `docs/decisions/0005-…`. This design does not repeat it.

## Risks / Trade-offs

- [v3 is a preview; an upgrade changes shared pieces] → Pin Wagtail's
  minor version. The contract check fails on any blog shape change. Read
  the v3 changelog on upgrade.
- [Wagtail's v3 endpoints are reachable inside the VPN, including
  anonymous image and document listing] → Accepted for VPN-only access.
  Only administrators create API tokens, because tokens unlock writes.
- [Sites send many `tag_exclude` values per request] → `Exists`
  subqueries are cheap. Measure on the full import.
- [Unpaginated sitemap at full size, about 5,400 posts] → Fixed query count
  using `values()`, about 500 KB. Paginate later if measurement shows a
  need.
- [Scheduled posts never go live without `publish_scheduled`] → Tracked
  outside this change in `docs/wordpress-blog-migration-follow-up.md`
  (before switching the first website). Expired posts are already excluded
  at read time by checking `expire_at`.

## Rehearsal measurements

Measured on 2026-12-09 against `sites_cms_rehearsal` (440 posts, 388 live,
5 categories, 83 groups, 1,965 tags, 100 authors) using Django's test client
(10 warm runs each, local PostgreSQL 16):

| Request | Queries | Matches | Size | Median (min–max) |
|---|---:|---:|---:|---:|
| `GET /posts/` (unfiltered, `limit=20`) | 6 | 388 | 33.3 KB | 48.0 ms (33.6–205.6) |
| `GET /posts/?category=canonical-blog` (`limit=20`) | 6 | 266 | 26.1 KB | 59.6 ms (28.4–76.4) |
| `GET /posts/?category=ubuntu-tech-blog` + 3 `tag_exclude` (`limit=20`) | 6 | 257 | 27.4 KB | 50.7 ms (37.2–68.0) |
| `GET /posts/?category=canonical-blog&include=body&limit=12` | 10 | 266 | 96.5 KB | 59.1 ms (37.5–78.3) |
| `GET /posts/{slug}/?category=canonical-blog` (6-tag post) | 5 | 1 | 10.1 KB | 16.5 ms (12.9–23.2) |
| `GET /posts/{slug}/related/?category=canonical-blog` (6-tag post) | 9 | 4 | 5.1 KB | 63.2 ms (44.1–72.7) |
| `GET /sitemap/` (all live) | 2 | 388 | 37.9 KB | 17.0 ms (11.1–22.6) |
| `GET /sitemap/?category=ubuntu-tech-blog` + 3 `tag_exclude` | 2 | 257 | 24.8 KB | 15.1 ms (10.1–23.0) |

Smoke-checked 20 live posts containing rich-text images and media embeds:
all returned `200`, and `CmsRendition` (112) and `Embed` (1) row counts
were unchanged before and after reading. Re-measure once the full ~5,400-post
import is loaded.

## Migration Plan

1. Deploy `blog_api`. Nothing reads it yet, so deployment has no effect on
   the sites. Rollback is reverting the code. There are no migrations.
2. Move the sites one at a time, each in its own repository, following
   `docs/blog-api-consumers.md`: replace `canonicalwebteam.blog` with a
   small fetch module and switch its hard-coded WordPress IDs to slugs. If a
   site needs legacy WordPress response shapes while templates move, that is
   handled by `CmsBlogAPI`/`CmsBlogViews` in `canonicalwebteam.blog`.
   Rolling a site back
   means reverting its pull request: `canonicalwebteam.blog` 7.4.2 stays on
   PyPI.
3. Order: canonical.com, then cn.ubuntu.com, jp.ubuntu.com,
   canonical.design and snapcraft.io, then ubuntu.com last.
   - jp.ubuntu.com, canonical.design and snapcraft.io's sitemap call
     WordPress through `ubuntu.com/blog/wp-json`.
   - Every site's images come through `ubuntu.com/wp-content/uploads`.
   - So ubuntu.com keeps those proxies until the others have moved.
4. Site behaviour changes, applied while migrating:
   - `/blog/events-and-webinars` and the content-type filters are removed.
     The page returns 500 on ubuntu.com, canonical.com and cn.ubuntu.com
     today. No template in the five checked sites links to it.
     `blog/filters.html` is included nowhere.
   - snapcraft.io (`webapp/blog/views.py` on `main`), fixed on the way:
     - `/blog/api/snap-posts/<snap>` returns 500 for kata-containers,
       lxd and vlc. Likely cause (from reading the code, not confirmed,
       because WordPress returns 403 to us): it looks up the tag
       `"snapcraft.io"`, cleaned to `snapcraftio`, but the tag's slug is
       `snapcraft-io`. The empty result then fails on `["id"]`. The fix is
       to check membership with the tag slug `snapcraft-io`.
     - `/blog/api/series/<series>` returns `[]` for `snaps-of-the-month`.
       `get_articles(series)` passes the series slug where tag IDs are
       expected. The fix is to filter with `tag=scseries<series>`.
     - Snap tags are stored with cleaned slugs: `sc:snap:lxd` becomes
       `scsnaplxd` (276 such tags). Sites look up `scsnap<name>`.
5. Archive `canonicalwebteam.blog` once the last site moves off WordPress.

## Open Questions

- Image storage: assets.ubuntu.com or S3-compatible. This needs no code
  change here, because URLs come from the storage backend.
