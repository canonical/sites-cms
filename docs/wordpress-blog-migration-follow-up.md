# After the WordPress blog import

Importing posts into Wagtail and switching a website to read them are
separate milestones. This is a list of future requests for the CMS, web
and editorial teams. Each item says when it matters and how to tell it is
finished. When a request is taken up, link its issue or OpenSpec change
here; keep its requirements in that change.

## Before switching the first website

1. **Agree how websites look up content.** Inventory the WordPress numbers
   still used by each consumer, including their kind (tag, group, category
   or author) and expected slug. Decide which clients need to keep sending
   numbers and which can move to slugs. Check that a known filter such as
   tag `1304` still returns MAAS posts. Record obsolete and wrong-kind IDs
   explicitly rather than creating terms to make a check pass. Agree how
   the delivery API identifies new Wagtail content as well as imports.
2. **Check site listings and article metadata separately.** Compare post
   IDs on the old and new main listings, language sites, featured panels
   and press centre. Check posts on two sites, announcements, and sticky
   posts. Decide what to show wherever an old site filtered by Webinars,
   Events or Community: the new CMS treats these posts as articles. Check
   the tag-based listings on canonical.design and snapcraft.io too. For
   individual Ubuntu articles, compare card labels, preferred search URL
   and `noindex` using examples with more than one group.
3. **Keep old article and media links working.** Test real bookmarked
   article URLs, including percent-encoded Chinese and Japanese slugs,
   and every published slug changed by the import. Check old upload URLs,
   thumbnails, downloads and cached image links on the public sites. Use
   the import report to add redirects where the destination changed. A
   passing check reaches the intended article or file without WordPress
   and does not expose a draft, private post or restricted file.
4. **Switch each consumer and rehearse switching back.** Include the
   shared blog module, RSS, sitemaps, latest-news widgets, draft previews,
   direct API callers and users of the ubuntu.com WordPress proxy. Agree
   who signs off each site. Compare the old and new results after cache
   expiry, check access to non-public posts, and rehearse switching back
   for one site. Put the operating steps in the [cutover runbook](runbooks/README.md).
5. **Schedule `manage.py publish_scheduled` in the charm.** Wagtail does
   not publish future-scheduled posts on its own; `publish_scheduled` must
   run on a regular schedule in production (for example every few minutes).
   The charm does not run it yet. Note that the blog API already hides
   expired posts at their expiry time without waiting for
   `publish_scheduled`, so this gap affects future-scheduled posts going
   live. Done when a local or staging deployment automatically publishes a
   scheduled post and it appears in `/api/v3/blog/posts/`.

## Once editors and websites use Wagtail

6. **Resolve items flagged for editorial review.** Assign the import
   report to an editor: posts without destinations, unresolved bylines,
   missing files, and content held back from publication. Record a
   disposition per item (fixed, intentionally omitted, or still owned by
   someone). Review recurring HTML fallbacks and accessibility issues,
   including image alt-text, captions and table headers, before proposing
   any new editor block. Use the results to update the editor guide.
7. **Retire WordPress only after traffic and recovery checks.** Check
   remaining requests for articles, feeds, proxies and uploads over an
   agreed observation period. Confirm that Wagtail's database **and**
   media can be restored together. Agree who can access the raw records
   and how long to keep snapshots and backups containing private posts
   or author emails. Remove temporary copies and revoke the migration
   credentials once catch-up and rollback no longer need them.
