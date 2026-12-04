# Migrate blogs from WordPress

How to move the WordPress blog into the CMS on staging or production, keep
it up to date until cutover, hand over the results and sign off. The
tool's commands are described in
[development.md](../development.md#the-wordpress-migration-tool); this page
is the order to run them in.

Every command runs from the repository root of a checkout at **the same
revision as the deployed CMS**, with its dependencies installed:

```bash
uv sync --locked --group wordpress-migration
export PYTHONPATH=sites_cms
export DJANGO_SETTINGS_MODULE=sites_cms.settings.production
# plus the CMS's production variables: POSTGRESQL_DB_CONNECT_STRING,
# DJANGO_SECRET_KEY, DJANGO_ALLOWED_HOSTS, DJANGO_BASE_URL, and the media
# storage settings
WP="uv run --group wordpress-migration python -m tools.wordpress_migration"
# The private working folder: the default for --out. Reports go here too.
OUT=.wordpress-snapshot
```

How to run commands on a production unit (charm action or shell) is still
open; it changes where these lines are typed, not what they are.

## Before the first run

| Check | Why |
|---|---|
| Object storage for uploads (task A4) is live | The database stores only a file's path, so the bytes must live somewhere that survives a redeploy. On a unit's local disk they do not: the database would keep paths to missing files |
| A database role for the job | It needs to write CMS tables, as the web role does, and to create and own the `wordpress_migration` schema. The web role needs no access to that schema |
| WordPress credentials | An application password for a WordPress administrator, given only to the job: in its environment or in a `.wordpress-migration.env` readable only by the operator. Never to the web service |
| A private working folder | For snapshots (`--out`, default `.wordpress-snapshot/`). It holds drafts, private posts and authors' emails. Readable only by the operator, on encrypted storage, and not backed up with general files |
| A retained-export location | Access-controlled, outside the CMS and outside the working folder. Agree its **owner** and **retention period** before the final run: it holds private posts and emails |

## What lives where

The database stores paths and text, never file bytes. That is why a backup
is always the database **and** the media together.

| Copy | Where | Kept until |
|---|---|---|
| WordPress uploads, the source | `…/wp-content/uploads/…` on WordPress | WordPress is retired |
| Snapshot: the data and copies of the files posts use | The `--out` folder, default `.wordpress-snapshot/<time>-<mode>/`. Private and git-ignored | Sign-off, then delete it |
| CMS files | Django's default storage: the object storage from task A4, locally `media/original_images/` and `media/documents/` | As long as the content |
| CMS content | PostgreSQL: `blog_*`, `assets_*` and Wagtail's tables | As long as the content |
| Job records | PostgreSQL schema `wordpress_migration` | Until the rollback window ends |
| Operator archive and consumer mapping | The retained location given to `--export-dir` and `--mapping-out` | Its agreed retention period |

### The job schema, start to finish

- The first real `load` creates it. `migrate`, `--dry-run` and `verify`
  never do.
- It holds one row per WordPress object: the original JSON, the newest
  and the last applied version, and the CMS object it became. Nothing in
  the CMS reads it, and the web role has no access. A crash cannot leave a
  page and its marker disagreeing, because both commit together.
- Back it up with the database during catch-up: it is the record of what
  was applied where.
- `verify --export-dir` copies it into the operator archive, which then
  stands alone.
- After the rollback window it can be dropped
  (`DROP SCHEMA wordpress_migration CASCADE`) with no effect on content or
  websites. Dropping it is final: a later load would not resume, and the
  archive becomes the only record.

## 1. Rehearse on staging

1. Take and **test-restore** a database and media backup of staging (see
   "Backups" below).
2. Fetch everything: `$WP fetch`. Note the time it takes.
3. See what would happen: `$WP load --dry-run --report $OUT/dry-run.json`.
4. Load: `$WP load --report $OUT/load.json`. Note the time.
5. Verify: `$WP verify --against-wordpress --report $OUT/verify.json`.
6. Editors spot-check posts, especially those listed as held, conflicted
   or with HTML fallbacks.
7. Run the independence check (below) on a disposable copy of staging.

Repeat until the load and verification are clean, or every remaining item
has an owner and a disposition.

## 2. First production load

1. Back up the production database **and** media storage at the same
   moment, and confirm the pair restores (see "Backups").
2. `$WP fetch`
3. `$WP load --dry-run --report $OUT/dry-run.json`. Read the counts. Nothing is
   written, not even the job schema.
4. `$WP load --report $OUT/load.json`. The first real load creates the
   `wordpress_migration` schema. Exit code 1 means some objects failed;
   they are listed in the report and are retried by the next load.
5. `$WP verify --against-wordpress --report $OUT/verify.json`

A load can be stopped and run again at any time. Only one load runs at a
time; a second one stops with "Another load is running".

## 3. Catch up daily until cutover

Editors keep working in WordPress, so keep the CMS up to date:

```bash
$WP fetch --since last
$WP load --report $OUT/load-$(date +%F).json
$WP verify --report $OUT/verify-$(date +%F).json
```

`--since last` starts an hour before the end of the newest completed
snapshot, so edits made during the previous fetch are not missed. A fetch
that fails publishes nothing; run it again.

Back up the `wordpress_migration` schema with the CMS database: it is the
record of what was applied, and a restore must bring both back together.

Things to watch in the load report:

| Outcome | Meaning | What to do |
|---|---|---|
| `conflicted` | An editor changed the page in the CMS after import, and WordPress has a newer version | Decide which wins. `$WP load --force` applies the newest WordPress version as a new revision |
| `held` | Imported as a draft: no placement category, blank title, password protected, unsafe or damaged content, or unusable dates | An editor reviews it |
| `outstanding` | A file, author or term was missing. Retried by every later load | Fix in WordPress, or record an exception |
| `missing_target` | An imported page was deleted in the CMS | It is not recreated. Confirm the deletion was intended |
| `failed` | A bug or bad data for one object; the rest loaded | Read the reason. It is retried by the next load |

## 4. Final reconciliation

Once WordPress is read-only for editors:

1. Back up the database and media together, as above.
2. Fetch everything again: `$WP fetch`. Not `--since`: only a full
   snapshot can show posts deleted in WordPress.
3. `$WP load --report $OUT/load-final.json`
4. Verify, write the operator export and the consumer mapping:

   ```bash
   $WP verify --against-wordpress \
     --exceptions exceptions.json \
     --export-dir <retained-export-location> \
     --mapping-out <path>/consumer-mapping-production.json \
     --environment production \
     --report $OUT/verify-final.json
   ```

   `exceptions.json` lists blockers that have been accepted, each with an
   owner, a disposition and a reason:

   ```json
   {"post:42": {"owner": "editorial", "disposition": "deleted on purpose", "reason": "duplicate"}}
   ```

   A visibility problem (a page that must not be public but is) cannot be
   excepted: fix it and verify again.

5. Verification must exit 0. Blockers are: posts or terms not loaded, a
   wrong placement, term order or legacy ID on a published post, a page
   public that must not be, a failed object, and a live article still
   relying on WordPress media.

## 5. Hand over

**Operator export.** `--export-dir` writes a folder named
`wordpress-archive-<time>`. It is complete only when it has `export.json`;
an interrupted export leaves earlier ones as they were. Copy it to the
retained-export location and check it there:

```bash
cd wordpress-archive-<time>
sha256sum -c SHA256SUMS
jq '.[] | select(.kind == "post" and .wp_id == 132735)' index.json
jq . records/post/132735.json
```

`index.json` lists every WordPress object by kind and ID with its outcome,
reason and CMS target as of `verified_at`. `records/<kind>/<id>.json` holds
the archived source, including post bodies; treat the HTML in it as text,
never open it in a browser. Record the owner and retention period next to
it.

**Consumer mapping.** `--mapping-out` writes the WordPress ID → CMS ID map
for terms and authors, with no private content. Give it to the owner of
the website delivery API or compatibility layer. They own their copy from
then on. Record that they received it and have checked one filter, for
example that tag 1304 returns the MAAS articles.

## 6. Sign off

The migration is complete when:

- [ ] the final verification exits 0, with every exception listed with its
      owner and disposition,
- [ ] the operator export is in its retained location and its checksums
      pass there,
- [ ] the consumer mapping has been received and checked,
- [ ] the independence check has passed on staging.

Switching websites to the CMS, redirects and retiring WordPress are later
work: see the [post-import follow-up](../wordpress-blog-migration-follow-up.md).

## Independence check

The imported content must not depend on the tool. On a **disposable copy**
of a verified staging import:

1. With the tool present but idle: restart the CMS. Open, edit and publish
   one imported article. Check that its images display, its placements and
   ordered tags are kept, and note the IDs of posts the tag filter
   `tag_links__tag_id=<CMS ID of tag 1304 from the mapping>` returns.
2. Make the tool unavailable: remove `tools/wordpress_migration/`, unset
   the WordPress variables, and revoke the CMS role's access to the job
   schema (or rename it: `ALTER SCHEMA wordpress_migration RENAME TO
   wordpress_migration_hidden`).
3. Repeat step 1. The results must be the same.
4. Open the retained operator export and the consumer mapping on a machine
   without the tool, the database or WordPress; check the checksums and
   look up one retired post and tag 1304.

## Backups

A rollback needs the database **and** the media storage from the same
moment. Before every production run that writes:

1. Take both backups.
2. Restore them together somewhere disposable and check that an imported
   image displays.

The PostgreSQL charm takes database backups; media storage backups depend
on the object storage set up by task A4.

## Rollback

Restore the matching database and media backups taken before the run. That
removes the imported content and the job schema together. Removing the
tool, or archiving its OpenSpec change, is **not** a rollback: it changes
nothing in the CMS.

## Optional cleanup

After sign-off and the agreed rollback window, operators **may** remove the
job's resources. None of this publishes content, enables a filter or
undoes the import; leaving them in place is also fine.

| Resource | How to remove it |
|---|---|
| The job schema in the CMS database | `DROP SCHEMA wordpress_migration CASCADE;` Only this schema: it holds no CMS content |
| The job's database role | Drop it after the schema |
| WordPress application password | Revoke it in WordPress |
| Snapshots and reports in the working folder | Delete the folder. Keep the retained export, which is separate |
| The tool's code | Remove `tools/wordpress_migration/` and its dependency group in a normal pull request |

Keep the retained operator export and the consumer mapping for as long as
their agreed retention policy says.
