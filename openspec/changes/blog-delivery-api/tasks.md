# Tasks

The prototype in `git stash` on branch `WD-40517-enable-wagtail-rest-api`
("wagtail-blog-demo prototype") has a working first version of the router,
filters and schemas. Reuse it where it fits. Run `make lint`, `make test`
and `make check-migrations` at the end of every group.

## 1. Mount the v3 API

- [x] 1.1 Add `wagtail.api.v3` to `INSTALLED_APPS` and mount `wagtail.api.v3.urls.api` at `api/v3/` before Wagtail's page routes. Verify `/api/v3/openapi.json` returns 200 and that `make check-deploy` passes.
- [x] 1.2 Create the `blog_api` app (with `tests/`) that adds its router at `/blog/` from `AppConfig.ready()`. Add `blog_api` to the deprecation-warning filters in `pyproject.toml`. Verify `/api/v3/blog/` operations appear in the OpenAPI document.
- [x] 1.3 Move the `blog_index` and `make_post` fixtures to the root `conftest.py` so every app's tests can use them. Verify the existing `blog` tests still pass.
- [x] 1.4 Record "websites read CMS content through Wagtail's v3 API" in `docs/decisions/0005-read-content-through-wagtail-v3-api.md`, covering the exposed v3 surface behind the VPN and who may create API tokens. Verify it is linked from the decisions list if one exists.

## 2. Posts: scope, filters and listings

- [x] 2.1 Query live, public posts with `AllowAnonymous`. Test that drafts, future-scheduled, expired and view-restricted posts never appear, including for a signed-in admin and a request carrying an API token.
- [x] 2.2 Implement the filter schema (`category`, `tag`, `group`, `tag_exclude`, `author`, `featured`, `exclude`, `after`, `before`) with `Exists` subqueries. Test each filter, AND across filters, any-of within a filter, inclusive `after` and exclusive `before` in UTC, and that an unknown inclusion slug matches nothing while an unknown exclusion slug has no effect.
- [x] 2.3 Reject undeclared query parameters and wrongly typed values with 422 problem documents. Test `tags=maas` and `after=yesterday`.
- [x] 2.4 Implement `GET /posts/` with v3 pagination (default and maximum 20), newest first by publish date and then ID. Test `count`, `offset` past the end, `limit=21` returning 400, and that the query count stays the same for 2 and 20 posts.
- [x] 2.5 Implement the post summary schema (plain text, ISO 8601 UTC, ordered `groups`/`tags` as `{slug, name}`, nullable `author`/`featured_image`, author without email or account) and `include=body`. Test a title containing `&` and `<`, a post without an image, group order, and that `body_html` appears only with `include=body`.

## 3. Bodies, images and single posts

- [x] 3.1 Render `body_html` from the blocks, with absolute file and image URLs taken from the storage URL or the request host. Test a rich-text image, an HTML block with a root-relative link, and a protocol-relative URL left unchanged.
- [x] 3.2 Create rich-text renditions when a post is published, and never during a read: use the original image when a rendition is missing. Test that reading a just-published post creates no rendition rows or files.
- [x] 3.3 Implement `GET /posts/{slug}/` with the scope filters (`category`, `tag`, `group`, `tag_exclude`) and `seo_title`/`search_description`. Test 404 for a post outside the scope, 404 for a draft, and a percent-encoded non-ASCII slug.
- [x] 3.4 Implement `GET /posts/{slug}/related/` ranked by shared tags, then date and ID, with `limit` from 1 to 10, using the link table rather than `post.tag_links`. Test ranking, ties, scope, a post without tags, and that a post never relates to itself.
- [x] 3.5 Implement `GET /sitemap/` returning slug and `updated_at` (last published time, falling back to the publish date) for the whole scope. Test the scope and a fixed query count.

## 4. Terms, authors, errors and caching

- [x] 4.1 Implement slug lookups for categories, groups (with the parent slug), tags and authors. Test 404s, and that author responses never include email or account.
- [x] 4.2 Return problem documents for every error. Test the content type and fields on 400, 404 and 422.
- [x] 4.3 Add `Cache-Control: public, max-age=BLOG_API_CACHE_SECONDS` (60) and ETags with `304` for a matching `If-None-Match`. Test both headers and a 304 with an empty body.

## 5. Contract and documentation

- [x] 5.1 Commit `blog_api/tests/openapi-blog.json` (blog paths and their schemas only) and add a test that fails on any difference and names the field. Verify it fails when a schema field is renamed locally.
- [x] 5.2 Document the blog API in `docs/development.md`: endpoints, filters, caching, the contract check and how to update its copy. Verify that the examples in the docs run against `make run` with seed data.

## 6. Operations and consumer handoff

- [x] 6.1 Write `docs/blog-api-consumers.md` for `blog_api`. Cover each site's scope as slugs, passing scope filters on all four post endpoints (`/posts/`, `/posts/{slug}/`, `/posts/{slug}/related/`, `/sitemap/`), the migration order (ubuntu.com last), switching hard-coded WordPress IDs to slugs, the snapcraft.io defects and fixes from design.md, dropping events and webinars, and rollback. Verify every slug in it exists in the rehearsal database.
- [x] 6.2 Check the delivery API against the rehearsal import (`sites_cms_rehearsal`), and record the query counts and response times of the listing, related posts and sitemap in the change.

## Workflow follow-up

- Scheduling `manage.py publish_scheduled` in the charm is tracked in `docs/wordpress-blog-migration-follow-up.md` (before switching the first website).
- Sites still on WordPress-era templates are covered by `CmsBlogAPI` and `CmsBlogViews` in the external `canonicalwebteam.blog` package; no compatibility layer is needed in the CMS.
- Each site's migration is done in that site's repository, following `docs/blog-api-consumers.md`.
- Archive this change after review.
