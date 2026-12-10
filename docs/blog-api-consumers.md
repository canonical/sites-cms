# Blog API consumer guide

How websites move from WordPress (`canonicalwebteam.blog`) to the CMS blog
delivery API at `/api/v3/blog/`.

The CMS is reachable only from inside the VPN; websites call it from their
servers, never from browsers. All blog endpoints are read-only (`GET`) and
anonymous — no API token is needed. Browse the live schema at
`/api/v3/docs/` or fetch `/api/v3/openapi.json`.

## Always pass your site's scope on every post call

All websites share one pool of blog posts in the CMS. A site's **scope** is
the set of `category`, `tag`, `group` and `tag_exclude` parameters that
select its slice of posts.

Pass your scope parameters on **every** post endpoint:

- `GET /api/v3/blog/posts/` — lists only posts in your scope
- `GET /api/v3/blog/posts/{slug}/` — returns `404` if a post is outside your
  scope, so another site's slug cannot be rendered on your domain
- `GET /api/v3/blog/posts/{slug}/related/` — restricts related posts to your
  scope; **omitting your scope leaks posts from other sites** (for example
  a Chinese `cn-blog` post showing up under a `canonical.com` article)
- `GET /api/v3/blog/sitemap/` — lists only slugs in your scope

A repeated parameter matches **any** of its values (OR). Different
parameters combine with **AND**. Unknown inclusion slugs return `count: 0`
(or `[]`), and unknown exclusion slugs have no effect, so deleting a term in
the CMS never breaks a website. Unknown parameter names return `422`.

## Per-site scopes

Slugs below were verified against the CMS rehearsal import and
`tools/wordpress_migration/consumer_inventory.json`.

| Site | Scope query parameters | Notes |
|---|---|---|
| `canonical.com` | `category=canonical-blog` | Main Canonical blog |
| `ubuntu.com` | `category=ubuntu-tech-blog&tag_exclude=not-ubuntu&tag_exclude=langkr&tag_exclude=kubeflow-news` | Featured announcements also use `category=announcements`; topic listings add `tag=openstack`, etc. |
| `cn.ubuntu.com` | `category=cn-blog` | Chinese blog |
| `jp.ubuntu.com` | `category=jp-blog` | Japanese blog |
| `canonical.design` | `tag=design` | Design blog |
| `snapcraft.io` | `tag=snapcraft-io&tag_exclude=jp&tag_exclude=cn&tag_exclude=kubeflow-news` | Use `snapcraft-io`, not `snapcraft` (see `snapcraft.io` fixes below) |
| `maas.io` | `tag=maas` | MAAS blog feed/cards |

> **Draft previews (`staging-blogs`):** the blog delivery API returns only
> live, public, unexpired posts. The legacy `staging-blogs` WordPress tag
> does not expose drafts through `/api/v3/blog/`. Draft preview is out of
> scope for this API.

## Switching hard-coded WordPress IDs to slugs

The CMS API has no WordPress IDs; every filter takes a slug. Replace the
legacy IDs in each site's code as follows:

| Legacy WP ID | Kind | CMS slug | Action |
|---|---|---|---|
| `4877` | category | `ubuntu-tech-blog` | `category=ubuntu-tech-blog` |
| `4878` | category | `canonical-blog` | `category=canonical-blog` |
| `4879` | category | `cn-blog` | `category=cn-blog` |
| `4880` | category | `jp-blog` | `category=jp-blog` |
| `4881` | category | `announcements` | `category=announcements` |
| `1304` | tag | `maas` | `tag=maas` |
| `1239` | tag | `design` | `tag=design` |
| `1327` | tag | `openstack` | `tag=openstack` |
| `2996` | tag | `snapcraft-io` | `tag=snapcraft-io` |
| `3184` | tag | `jp` | `tag_exclude=jp` |
| `3265` | tag | `cn` | `tag_exclude=cn` |
| `3408` | tag | `kubeflow-news` | `tag_exclude=kubeflow-news` |
| `3960` | tag | `not-ubuntu` | `tag_exclude=not-ubuntu` |
| `4491` | tag | `langkr` | `tag_exclude=langkr` |
| `4905` | tag | `staging-blogs` | Drop — drafts are never returned by the delivery API |
| `3599`, `4138`, `4869` | tag | *(deleted in WordPress)* | Drop |
| `1479` | group | `desktop` | Was passed as a tag ID by mistake; use `group=desktop` if intended, otherwise drop |

## Endpoints and response shapes

| Endpoint | Query parameters | Purpose |
|---|---|---|
| `GET /api/v3/blog/posts/` | Scope filters + `author`, `featured`, `exclude` (post IDs), `after` (inclusive UTC date), `before` (exclusive UTC date), `include=body`, `limit` (default/max 20), `offset` (default 0) | Listings, archives, featured panels, RSS feeds (`include=body`) |
| `GET /api/v3/blog/posts/{slug}/` | Scope filters | Single article (`body_html`, `seo_title`, `search_description`) |
| `GET /api/v3/blog/posts/{slug}/related/` | Scope filters + `limit` (1–10, default 4) | Related posts ranked by shared tags, then publish date and ID |
| `GET /api/v3/blog/sitemap/` | Scope filters | Unpaginated `{slug, updated_at}` list for sitemap XML |
| `GET /api/v3/blog/categories/{slug}/` | none | Category `{slug, name, description}` |
| `GET /api/v3/blog/groups/{slug}/` | none | Group `{slug, name, description, parent}` (`parent` is a slug or `null`) |
| `GET /api/v3/blog/tags/{slug}/` | none | Tag `{slug, name, description}` |
| `GET /api/v3/blog/authors/{slug}/` | none | Author `{slug, name, job_title, bio, photo}` (never email or account) |

Key response guarantees:

- **Plain text:** `title`, `excerpt`, `seo_title`, `search_description` and
  term/author text fields are plain text, not HTML-escaped. Let your
  template engine escape them as usual.
- **Dates:** ISO 8601 in UTC (e.g. `2026-11-03T09:30:00Z`).
- **Term order:** `groups` and `tags` preserve the editor's order, so
  `groups[0]` is the post's primary group.
- **Images:** `featured_image` and `author.photo` give the original file's
  absolute `url`, `width`, `height` and `alt` (or `null` when unset). Each
  site resizes images itself (e.g. through its Cloudinary `image()` helper).
- **Bodies:** `body_html` is rendered HTML with absolute URLs for CMS files
  and images. Only pass `include=body` when you need full bodies (such as
  RSS feeds), since summaries without bodies run in a fixed 6 queries.
- **Caching:** `200` responses include `Cache-Control: public, max-age=60`
  and an `ETag`; send `If-None-Match` to get `304 Not Modified`.
- **Errors:** `400`, `404` and `422` return `application/problem+json` with
  `type`, `title`, `status` and `detail` (plus `errors` on `422`).

> **Sites still on WordPress-era templates:** if a site needs legacy
> WordPress response shapes (`title.rendered`, `excerpt.raw`,
> `_embedded["wp:featuredmedia"]`, pull-quote markup) before updating its
> templates, `canonicalwebteam.blog` 8.0's `CmsBlogAPI` and `CmsBlogViews`
> serve the same article shapes from `/api/v3/blog/`. Swap the two classes in
> the site; the blueprint, routes and template context stay the same. See
> the package README's "Reading posts from the sites CMS" section.

## Migration order (`ubuntu.com` last)

Migrate one site at a time, each in its own repository:

1. `canonical.com`
2. `cn.ubuntu.com`, `jp.ubuntu.com`, `canonical.design`, `snapcraft.io` (in
   any order)
3. **`ubuntu.com` last**

`ubuntu.com` must go last because:

- `jp.ubuntu.com`, `canonical.design` and `snapcraft.io`'s sitemap currently
  reach WordPress through `ubuntu.com/blog/wp-json`.
- Every site's WordPress images are served through
  `ubuntu.com/wp-content/uploads`.

Keep those proxies on `ubuntu.com` until every other site has moved. Once
`ubuntu.com` has moved too, `canonicalwebteam.blog` can be retired.

## Site clean-ups while migrating

### Drop `/blog/events-and-webinars` and content-type filters

Remove `/blog/events-and-webinars` and the unused content-type filter UI
(`blog/filters.html`) as each site moves. The page already returns `500` on
`ubuntu.com`, `canonical.com` and `cn.ubuntu.com`, nothing links to it, and
the CMS does not model events or webinars.

### `snapcraft.io` defects to fix on the way

Fix these three issues in `snapcraft.io` (`webapp/blog/views.py`) when
replacing `canonicalwebteam.blog`:

1. **`/blog/api/snap-posts/<snap>` (500 for `kata-containers`, `lxd`, `vlc`):**
   the existing code cleans `"snapcraft.io"` to `snapcraftio`, which does not
   match the real tag slug `snapcraft-io`. Check membership using
   `tag=snapcraft-io`.
2. **`/blog/api/series/<series>` (empty `[]` for `snaps-of-the-month`):**
   the existing code passes the series slug where tag IDs are expected.
   Filter with `tag=scseries<series>` (for example
   `tag=scseriessnaps-of-the-month`).
3. **Per-snap tags (`sc:snap:<name>`):** the importer cleans colons out of
   tag slugs, so `sc:snap:lxd` is stored as `scsnaplxd` (276 such tags in the
   rehearsal import, e.g. `scsnaplxd`, `scsnapvlc`, `scsnapkata-containers`).
   Filter with `tag=scsnap<name>`.

## Rollback

- **CMS side:** `blog_api` adds no database migrations; rolling back is a
  normal code revert.
- **Website side:** each site replaces `canonicalwebteam.blog` in its own
  pull request. Rolling a site back means reverting that pull request —
  `canonicalwebteam.blog` `7.4.2` remains on PyPI, and WordPress stays up
  until all sites have migrated.
