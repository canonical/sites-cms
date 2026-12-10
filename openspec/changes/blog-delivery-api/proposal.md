# Proposal

## Why

Six websites read blog posts from WordPress through `canonicalwebteam.blog`.
The posts now live in the CMS (`blog-content-models`, `wordpress-blog-import`),
but the CMS has no way to serve them. The goal is for every site to render
content from the CMS. The blog is the first content to move.

## What Changes

- A read-only blog API mounted inside Wagtail's v3 API at `/api/v3/blog/`.
  It reuses v3's anonymous access, pagination, error format and OpenAPI
  docs, so it improves as v3 improves. It adds only what the native page
  endpoints cannot do for a blog: card-ready listings, filters on terms and
  dates, related posts and sitemap entries.
- Clean, stack-independent responses: plain text, ISO 8601 dates in UTC,
  terms as `{slug, name}`, and the body rendered to HTML with absolute file
  URLs. All filters use slugs. There are no WordPress IDs or WordPress-style
  field names.
- A contract test of the blog operations in the OpenAPI document, so a
  Wagtail upgrade cannot change a response shape unnoticed.
- A consumer guide in `docs/` for the site migrations: per-site scope, the
  migration order (ubuntu.com last), and the snapcraft.io defects to fix on
  the way.

Not in this change: the WordPress-shape compatibility layer (it lives in the
`canonicalwebteam.blog` package as `CmsBlogAPI` and `CmsBlogViews`), scheduling
`manage.py publish_scheduled` in
the charm (tracked in `docs/wordpress-blog-migration-follow-up.md`), changes
inside the six site repositories, draft preview, events and webinars (unused
by any site), RSS and sitemap XML (built by each site), image storage (left
open), and adding a Wagtail `Site` (not needed by these endpoints).

## Capabilities

### New Capabilities

- `blog-delivery-api`: the permanent read API for blog posts, terms and
  authors. It covers scope and filters, response shapes, related posts,
  sitemap entries, caching, errors and the OpenAPI contract.

### Modified Capabilities

None. The API reads posts as `blog-posts`, `blog-taxonomy` and
`blog-authors` define them, without changing those requirements.

## Impact

- New app `blog_api`. `wagtail.api.v3` is added to `INSTALLED_APPS` and
  mounted at `/api/v3/`. That also exposes Wagtail's own v3 endpoints
  (pages, images, documents, snippets, sites) to anyone inside the VPN.
  Writes need an API token.
- Rich-text image renditions are made when a post is published, so reading
  the API never writes files.
- No model changes, no migrations, no new environment variables.
- Websites: each site replaces `canonicalwebteam.blog` with its own small
  fetch module. That work is in each site's repository, guided by the
  consumer guide. The package is retired after the last site moves.
- A project-wide decision is recorded: websites read CMS content through
  Wagtail's v3 API.
