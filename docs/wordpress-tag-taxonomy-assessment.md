# WordPress to Wagtail: blog tag taxonomy assessment

**Assessment date:** 30 November 2026  
**Decision:** How should we introduce the taxonomy sheet’s approved Child tags without losing existing classifications or changing which articles appear on Canonical’s websites?

## Executive summary

**Migrate each blog post with its existing tag assignments and placement categories. Introduce the approved Child-tag list separately to control what editors can select for new work.** An existing tag can remain attached to an imported article without being offered on new articles.

Of the taxonomy sheet’s **170 rows**, **140 match both a WordPress ID and slug**. These represent **133 distinct tags** because some entries repeat. Another **10 rows have likely corrections** and **20 have no verified WordPress match**.

The difference matters because websites use tags to select articles for listings, exclude articles from them, and find draft previews. Even if all 10 corrections are approved, replacing existing tags with sheet tags would remove at least one tag from **4,152 of 5,449 published articles (76%)**. Of those, **673 would lose every tag**. Those losses are avoidable if the approved list controls new selections rather than rewriting past assignments.

## 1. What was checked

The assessment compared the supplied *Tag taxonomy – ubuntu.com – Engage pages, assets, webpages and blog posts* CSV with the live WordPress tag catalogue and the actual category and tag IDs assigned to individual posts.

| Data checked | Coverage |
| --- | ---: |
| Taxonomy sheet | 170 Child-tag rows under 12 parent headings |
| WordPress tag catalogue | 1,965 tags |
| Published posts | 5,449 |
| Draft, private and scheduled posts | 171 draft, 19 private, 1 scheduled |
| **Total posts checked** | **5,640** |

Pending, retired and trashed posts were excluded from the assignment analysis because the migration plan does not create new Wagtail articles for those statuses. The website examples below were checked against specific consumer queries and source code; they are not an exhaustive audit of every website filter. Counts are a dated snapshot and will change as editors update WordPress.

## 2. Where the sheet and WordPress differ

| Finding | Sheet rows | Implication |
| --- | ---: | --- |
| ID and slug both match WordPress | 140 | These resolve to 133 distinct WordPress tags and are the starting map. |
| Slug matches, but the ID is blank or invalid | 7 | WordPress supplies a likely ID for review. |
| Supplied ID or slug conflicts with WordPress | 2 | Correct Security and Kafka before using these rows for import. |
| Child label matches, but both ID and slug are blank | 1 | Ubuntu is a likely match; confirm the broad WordPress tag is intended. |
| Supplied numeric ID was not found and the slug did not match | 17 | These are not verified mappings. They may still be valid terms for future CMS use. |
| No exact match by supplied slug or Child label | 3 | NIS2, Home labs and Broadcom can be proposed as new CMS tags. Do not infer historical assignments. |
| **Total** | **170** | **140 matching rows, 10 likely corrections, 20 without a verified match.** |

### The 10 likely corrections

| Child tag | Finding and proposed correction |
| --- | --- |
| Security | The sheet gives `4195`, which belongs to Identity Management. Security is `1364`, slug `security`. Using the sheet ID blindly would misclassify posts. |
| Identity management | Its slug `identity-management` matches `4195`; the sheet leaves the ID blank. |
| Kafka | ID `3727` is correct. The slug is `kafka`, not `kafda`. |
| Hardening | The sheet’s ID is `ce`; slug `hardening` matches `4464`. |
| Compliance | Slug `compliance` matches `1228`; the ID is blank. |
| Data center | Slug `data-center` matches `3762`; the ID is blank. |
| Data engineering | Slug `data-engineering` matches `4904`; the ID is blank. |
| Chisel | Slug `chisel` matches `4849`; the ID is blank. |
| Careers | Slug `careers` matches `2038`; the ID is blank. |
| Ubuntu | Both fields are blank. WordPress tag `1564`, slug `ubuntu`, appears on 608 published posts. Confirm the intended meaning before approving it. |

The **17 rows with unverified numeric IDs** are Expanded Security Maintenance, Platform security, Security notices, IT management, SQL, SecOps, NXP, AAEON, ADLINK, Congatec, Witekio, PNY, Manufacturing, Pharmaceutical, Energy and Utilities, Independent Software Vendors, and Charm Hub. An unverified mapping is not a reason to reject the term; it is a reason not to attach it automatically to historical articles.

### Repeated entries: one identity or two meanings?

*Design*, *Events*, *Ubuntu Pro* and *Ubuntu Pro for Devices* appear under more than one parent heading. One selectable term can be discoverable under several headings without creating duplicate CMS tags. *MySQL* also repeats. *Postgres* and *PostgreSQL* both point to `2503`.

**IBM and IBM Cloud** need an editorial decision. Both point to `1277`, slug `ibm`. That establishes which source tag the rows identify, but not that every article about IBM should be classified as IBM Cloud.

## 3. Impact of replacing existing tags with sheet tags

These counts represent **published articles**, not tags. The last column models a possible outcome if the taxonomy owner approves all 10 likely corrections.

| Outcome for an article | 133 verified IDs only | With all 10 likely corrections |
| --- | ---: | ---: |
| Keeps every existing tag | 722 | 857 |
| Keeps some tags but loses others | 3,407 | 3,479 |
| **Loses every existing tag** | **880** | **673** |
| Already has no tags | 440 | 440 |
| **Total published articles** | **5,449** | **5,449** |

Correcting the spreadsheet improves the mapping but does not fix the underlying loss. Even with all corrections, 3,479 articles lose some tags and 673 lose all of them. The 440 articles already without tags are a different case: having no approved tag should not by itself prevent publication or determine site placement.

## 4. Verified website and editorial consequences

| Use case | Finding | Consequence |
| --- | --- | --- |
| Snapcraft blog listing | The site uses `snapcraft-io` (`2996`), absent from the sheet. The sheet’s *Snapcraft* is `snapcraft` (`1941`). With identical exclusions, the existing query returns 280 articles and the substituted query returns 185. | **160 current articles disappear and 65 different ones appear.** The two tags are not synonyms. |
| Ubuntu main blog | The listing selects Ubuntu category `4877` and excludes tags `3408`, `3960` and `4491`. None is in the sheet. The filtered query returns 4,765 posts; the category alone returns 4,818. | Removing the exclusions could **show 53 articles currently kept off the listing**. |
| Ubuntu draft previews | The preview configuration uses `staging-blogs` (`4905`). It is absent from the sheet but appears on five non-public posts in the assessed statuses. | Removing it affects how posts are selected for preview. A published-only audit would miss this workflow. |
| Confirmed mappings | Design (`1239`), MAAS (`1304`) and OpenStack (`1327`) match the sheet and are used by website consumers. | Preserve these identities; they do not need to be renamed or renumbered for the migration. |

A lookup in the migration archive alone will not keep a website listing working. The consumer must still be able to find articles by its legacy filter. Editors also need a way to put **new** articles on that site once the legacy tag is no longer offered in the picker.

## 5. Recommended editorial and migration policy

| Situation | Recommended behaviour |
| --- | --- |
| An article has an approved tag | Preserve the assignment and its order. Make the tag selectable for new work. |
| An article has an off-list WordPress tag | Keep it as an existing legacy assignment, visible when reviewing the post but unavailable for ordinary new selections. Saving an unrelated title or body edit must not remove it. |
| An approved sheet tag does not exist in WordPress or has no article assignments | Make it selectable with zero assignments. Do not infer historical tags from titles, text or parent headings. All 133 verified tags already appeared on at least one published article in this assessment. |
| An article has no tags or only legacy tags | Import it normally if otherwise eligible. Do not invent a default tag or hold publication solely because there is no approved tag. |
| A legacy tag controls listing, exclusion or preview behaviour | Keep the existing filter usable until its website has a tested replacement. Provide a way to achieve the same outcome for new articles. |
| An article has multiple placement categories and tags | Keep all eligible placements and ordered tags. Limit which new tags can be selected, not how many. |
| A Child tag is listed under several sheet parents | Use one tag for a confirmed common identity. The sheet’s parent headings organise the vocabulary; they are not site-placement categories. |

Multiple selection is existing behaviour that the migration must preserve: **3,637 published posts have both multiple placement categories and multiple tags**. Categories and tags belong to the blog post, not to its individual image, text or table blocks.

## 6. Timing, ownership and acceptance

1. **During the import:** preserve the original assignments and their WordPress identities. Report unmatched terms, ambiguous mappings and consumer dependencies. Do not block an otherwise valid article merely because a tag is off-list.
2. **Before editor handover:** appoint a taxonomy owner, approve the corrected map, review the 20 unverified entries, and settle ambiguous repeated labels. Introduce the approved-only picker against a versioned list, so a sheet edit cannot silently change a re-import.
3. **Resolve the sheet’s exception policy:** its notes permit new tags without adding them to the list for *Hardware and Brands*, *Industries and Verticals*, and *Software and Frameworks*. This conflicts with a strictly closed picker. Use one approved picker and a request process for additions unless the taxonomy owner explicitly retains exceptions.
4. **Before switching each website:** compare the actual article IDs returned by its old and new listings, exclusions and previews. Verify that an editor can route a new post correctly as well. Retire a legacy tag only after both checks pass.

**Acceptance example:** [WordPress post 12](https://admin.insights.ubuntu.com/wp-json/wp/v2/posts/12?_fields=id,slug,categories,tags) has two placement categories (Canonical blog and Ubuntu tech blog) and three tags (Bazaar, MySQL and RDBMS). In Wagtail, an editor should be able to change its title, add a fourth approved tag and save. **Both categories and all three original tags must survive.** Bazaar should remain on that article without becoming selectable on a new one.

## Evidence and references

- Source CSV: `Tag taxonomy - ubuntu.com - Engage pages, assets, webpages and blog posts - Tags.csv`.
- [WordPress tag catalogue](https://admin.insights.ubuntu.com/wp-json/wp/v2/tags?per_page=100&_fields=id,name,slug,count), [Security](https://admin.insights.ubuntu.com/wp-json/wp/v2/tags/1364?_fields=id,name,slug), [Identity Management](https://admin.insights.ubuntu.com/wp-json/wp/v2/tags/4195?_fields=id,name,slug) and [Kafka](https://admin.insights.ubuntu.com/wp-json/wp/v2/tags/3727?_fields=id,name,slug).
- [Snapcraft listing configuration](https://github.com/canonical/snapcraft.io/blob/f714bdf4166bb73cc0b19292faa7491a21d97114/webapp/blog/views.py#L25-L30); compare [the current WordPress filter](https://admin.insights.ubuntu.com/wp-json/wp/v2/posts?tags=2996&tags_exclude=3184,3265,3408&per_page=1&_fields=id) with [the sheet tag and identical exclusions](https://admin.insights.ubuntu.com/wp-json/wp/v2/posts?tags=1941&tags_exclude=3184,3265,3408&per_page=1&_fields=id).
- [Ubuntu blog placement and exclusions](https://github.com/canonical/ubuntu.com/blob/4953cbd27f09f2ce4ee09034fda3c1213add5168/webapp/app.py#L636-L643) and [draft-preview configuration](https://github.com/canonical/ubuntu.com/blob/4953cbd27f09f2ce4ee09034fda3c1213add5168/webapp/app.py#L1162-L1174).
