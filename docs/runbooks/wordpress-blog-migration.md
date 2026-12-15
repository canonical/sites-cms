# Migrate blogs from WordPress

How to move the WordPress blog into the CMS on staging or production, keep
it up to date until cutover, hand over the results and sign off. Everything
runs through Juju actions on the deployed charm; no shell on the unit is
needed. The tool behind the actions is described in
[development.md](../development.md#the-wordpress-migration-tool).

## How the actions work

| Action | What it does |
|---|---|
| `wp-fetch` | Starts a fetch from WordPress into a new snapshot |
| `wp-load` | Starts loading a snapshot into the CMS |
| `wp-verify` | Starts checking the CMS against a snapshot; can write the handoff files |
| `wp-status` | Shows the current or last job, its log, the snapshots and the files to copy |
| `wp-stop` | Stops the running job |
| `wp-cleanup` | Deletes old snapshots or exports, or drops the job schema |

- **Unit 0 only.** Every action runs on `sites-cms/0`; any other unit refuses
  and says so. Its working folder is `/var/lib/wp-migration` in the
  `django-app` container.
- **Jobs run in the background.** `wp-fetch`, `wp-load` and `wp-verify`
  return a job ID straight away. A full fetch or load can take most of a
  day; follow it with `wp-status`. One job runs at a time.
- **The working folder does not survive the pod.** Snapshots, reports and
  exports are lost when the pod is recreated: every deploy (`juju refresh`,
  run by CI on each merge to `main`), a node drain, an eviction or a
  container crash. So:
  - pause merges to `main` (or disable the Deploy workflow) for the whole
    of a run, and until its files are copied off;
  - copy reports and exports off as soon as a job finishes;
  - after a loss, run `wp-fetch` again. Loads are not lost: what was applied
    is recorded in the database, and the next `wp-load` only applies what is
    left.
- **Copying files off.** `wp-status` prints a `juju scp` command for each
  report and export, for example:

  ```bash
  juju scp --container django-app sites-cms/0:/var/lib/wp-migration/reports/load-20261210T101500Z-3fa9.json .
  ```

In the commands below, `U=sites-cms/0`. `juju show-action sites-cms <action>`
lists every parameter. Those not used in the steps below:

| Parameter | Use |
|---|---|
| `wp-fetch mode=ids ids=12,34` | Fetch only these posts, for example to retry a few |
| `wp-load snapshot=<name>`, `wp-verify snapshot=<name>` | Use that snapshot instead of the newest; `wp-status` lists them |
| `wp-status tail-lines=100` | Show more of the job's log (default 20, at most 200) |

## Before the first run

| Check | Why |
|---|---|
| Object storage for uploads (task A4) is live | The database stores only a file's path, so the bytes must live somewhere that survives a redeploy. On a unit's local disk they do not: the database would keep paths to missing files |
| Room in the pod | A full snapshot is about 20–30 GB on the container's disk. Check the pod's ephemeral-storage limit and the node's free disk; `wp-status` shows `free-bytes` |
| WordPress credentials as a Juju secret | Only the job reads them. See below |
| Outbound HTTPS from the pod | To the WordPress API host and the upload hosts it can reach. Hosts it cannot reach are skipped (see "Hosts the pod cannot reach") |
| A retained-export location | Access-controlled, outside the CMS. Agree its **owner** and **retention period** before the final run: it holds private posts and emails |
| Deploys can be paused | See "How the actions work" |

Create the credentials secret once per model, and give the charm access:

```bash
juju add-secret wp-migration-creds \
  username=<wordpress user> application-password=<application password>
juju grant-secret wp-migration-creds sites-cms
juju secrets --format yaml   # note the secret's URI, secret:...
WP_SECRET=secret:<id>
```

`api-url=<url>` can be added; the default is
`https://admin.insights.ubuntu.com/wp-json/wp/v2`. The secret's URI is the
only thing that appears in action history. The job reads the values from a
RAM-only file it deletes at once; they never reach the web service's
environment, the disk or a report.

The job writes through the CMS's own PostgreSQL integration. The first real
load creates the `wordpress_migration` schema in the CMS database.

## What lives where

The database stores paths and text, never file bytes. That is why a backup
is always the database **and** the media together.

| Copy | Where | Kept until |
|---|---|---|
| WordPress uploads, the source | `…/wp-content/uploads/…` on WordPress | WordPress is retired |
| Snapshot: the data and copies of the files posts use | `/var/lib/wp-migration/snapshots/` on `sites-cms/0`. Private | The pod is recreated, or `wp-cleanup` |
| Job logs, reports and exports | `/var/lib/wp-migration/{jobs,reports,exports}/` on `sites-cms/0` | The pod is recreated, or `wp-cleanup`. Copy them off |
| CMS files | Django's default storage: the object storage from task A4 | As long as the content |
| CMS content | PostgreSQL: `blog_*`, `assets_*` and Wagtail's tables | As long as the content |
| Job records | PostgreSQL schema `wordpress_migration` | Until the rollback window ends |
| Operator archive and consumer mapping | The retained location, after `juju scp` | Its agreed retention period |

### The job schema, start to finish

- The first real `wp-load` creates it. Dry runs and `wp-verify` never do.
- It holds one row per WordPress object: the original JSON, the newest
  and the last applied version, and the CMS object it became. Nothing in
  the CMS reads it. A crash cannot leave a page and its marker disagreeing,
  because both commit together.
- Back it up with the database during catch-up: it is the record of what
  was applied where.
- `wp-verify export=true` copies it into the operator archive, which then
  stands alone.
- After the rollback window, `wp-cleanup drop-schema=true` drops it with no
  effect on content or websites. Dropping it is final: a later load would
  not resume, and the archive becomes the only record.

## 1. Rehearse on staging

1. Take and **test-restore** a database and media backup of staging (see
   "Backups" below).
2. Pause deploys.
3. Fetch everything, then follow it until it is `succeeded`. Note the time:

   ```bash
   juju run $U wp-fetch wp-credentials=$WP_SECRET
   juju run $U wp-status
   ```

4. See what would happen: `juju run $U wp-load dry-run=true`, then
   `wp-status` and copy the report off.
5. Load: `juju run $U wp-load`. Note the time.
6. Verify: `juju run $U wp-verify against-wordpress=true wp-credentials=$WP_SECRET`.
7. Copy the reports off. Editors spot-check posts, especially those listed
   as held, conflicted or with HTML fallbacks.
8. Run the independence check (below) on a disposable copy of staging.

Repeat until the load and verification are clean, or every remaining item
has an owner and a disposition. `mode=sample` fetches about 500 posts of
every kind for a quicker first rehearsal.

## 2. First production load

1. Back up the production database **and** media storage at the same
   moment, and confirm the pair restores (see "Backups").
2. Pause deploys.
3. `juju run $U wp-fetch wp-credentials=$WP_SECRET`
4. `juju run $U wp-load dry-run=true`. Read the counts in `wp-status`.
   Nothing is written, not even the job schema.
5. `juju run $U wp-load`. The first real load creates the
   `wordpress_migration` schema. A `failed` job with exit code 1 means some
   objects failed; they are listed in the report and are retried by the
   next load.
6. `juju run $U wp-verify against-wordpress=true wp-credentials=$WP_SECRET`
7. Copy the reports off, then resume deploys.

A load can be stopped (`wp-stop`) and started again at any time.

## 3. Catch up daily until cutover

Editors keep working in WordPress, so keep the CMS up to date:

```bash
juju run $U wp-fetch mode=since since=last wp-credentials=$WP_SECRET
juju run $U wp-load
juju run $U wp-verify
juju run $U wp-cleanup keep-snapshots=1
```

Wait for each job to finish (`wp-status`) before starting the next.
`since=last` starts an hour before the end of the newest completed
snapshot on the unit, so edits made during the previous fetch are not
missed. If the pod was recreated there is no snapshot to start from:
use `since=<the last catch-up date>` instead. A fetch that fails publishes
nothing; run it again. `keep-snapshots=1` keeps disk use down.

Back up the `wordpress_migration` schema with the CMS database: it is the
record of what was applied, and a restore must bring both back together.

Things to watch in the load report:

| Outcome | Meaning | What to do |
|---|---|---|
| `conflicted` | An editor changed the page in the CMS after import, and WordPress has a newer version | Decide which wins. `wp-load force=true` applies the newest WordPress version as a new revision |
| `held` | Imported as a draft: no placement category, blank title, password protected, unsafe or damaged content, or unusable dates | An editor reviews it |
| `outstanding` | A file, author or term was missing. Retried by every later load | Fix in WordPress, or record an exception |
| `missing_target` | An imported page was deleted in the CMS | It is not recreated. Confirm the deletion was intended |
| `failed` | A bug or bad data for one object; the rest loaded | Read the reason. It is retried by the next load |

## Hosts the pod cannot reach

Most images come from the WordPress media library on the API host. A few
older posts link files directly on `insights.ubuntu.com`, `blog.ubuntu.com`
or `ubuntu.com`, which the pod may not reach. Two options deal with that:

- **`download-hosts=`** (use this when you already know the pod cannot
  reach them). Files are downloaded only from the hosts you list; no
  request is made to the others, so nothing waits on a timeout:

  ```bash
  juju run $U wp-fetch wp-credentials=$WP_SECRET \
    download-hosts=admin.insights.ubuntu.com,secure.gravatar.com
  ```

- **`skip-unreachable-hosts=true`** (off by default; a safety net when you
  are not sure). A host is skipped for the rest of the run after 3 files in
  a row fail to connect or time out. Any answer from the host, even a 404,
  restarts the count, so a short network blip does not condemn a host. The
  WordPress API's own host, which serves the media library, is never
  skipped. A blocked host costs about a minute per file until the third
  failure, which the log shows (`Skipping the rest of the files on ...`).

When the fetch ends, its last log line says how many files were not
downloaded and why, for example
`Files not downloaded: 41 (38 host unreachable, 3 HTTP 404)`. `wp-status`
shows it in `log-tail`.

A file that is skipped is left empty: a featured image or author photo
stays unset, and a body file keeps its link and alt-text and is listed as
`outstanding`. A live post still relying on WordPress media is a blocker
in the final verification: fix it, or record an exception.

## 4. Final reconciliation

Once WordPress is read-only for editors:

1. Back up the database and media together, as above. Pause deploys.
2. Fetch everything again: `juju run $U wp-fetch wp-credentials=$WP_SECRET`.
   Not `mode=since`: only a full snapshot can show posts deleted in
   WordPress.
3. `juju run $U wp-load`
4. Verify, and write the operator archive and the consumer mapping:

   ```bash
   juju run $U wp-verify against-wordpress=true wp-credentials=$WP_SECRET \
     export=true environment=production \
     exceptions='{"post:42": {"owner": "editorial", "disposition": "deleted on purpose", "reason": "duplicate"}}'
   ```

   `exceptions` lists blockers that have been accepted, each with an owner,
   a disposition and a reason. A visibility problem (a page that must not
   be public but is) cannot be excepted: fix it and verify again.

5. The job must end `succeeded` with exit code 0. Blockers are: posts or
   terms not loaded, a wrong placement, term order or legacy ID on a
   published post, a page public that must not be, a failed object, and a
   live article still relying on WordPress media.
6. Copy the report, the archive and the mapping off with the commands
   `wp-status` prints, then resume deploys.

## 5. Hand over

**Operator export.** `export=true` writes
`exports/wordpress-archive-<time>.tar.gz`; it is only written once the
archive is complete. Copy it to the retained-export location and check it
there:

```bash
tar -xzf wordpress-archive-<time>.tar.gz
cd wordpress-archive-<time>
sha256sum -c SHA256SUMS
jq '.[] | select(.kind == "post" and .wp_id == 132735)' index.json
jq . records/post/132735.json
```

`index.json` lists every WordPress object by kind and ID with its outcome,
reason and CMS target as of `verified_at`. `records/<kind>/<id>.json` holds
the archived source, including post bodies; treat the HTML in it as text,
never open it in a browser. Record the owner and retention period next to
it. Then delete the unit's copy: `juju run $U wp-cleanup delete-exports=true`.

**Consumer mapping.** `exports/consumer-mapping-<environment>.json` is the
WordPress ID → CMS ID map for terms and authors, with no private content.
Give it to the owner of the website delivery API or compatibility layer.
They own their copy from then on. Record that they received it and have
checked one filter, for example that tag 1304 returns the MAAS articles.

## 6. Sign off

The migration is complete when:

- [ ] the final verification ended `succeeded`, with every exception
      listed with its owner and disposition,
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
2. Make the tool unavailable: remove the credentials secret
   (`juju remove-secret wp-migration-creds`) and drop the job schema
   (`juju run $U wp-cleanup drop-schema=true confirm="DROP wordpress_migration"`).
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
| The job schema in the CMS database | `juju run $U wp-cleanup drop-schema=true confirm="DROP wordpress_migration"`. Only this schema: it holds no CMS content |
| The credentials secret | `juju remove-secret wp-migration-creds` |
| WordPress application password | Revoke it in WordPress |
| Snapshots, reports and exports on the unit | `juju run $U wp-cleanup keep-snapshots=0 delete-exports=true`, or let the next deploy remove them |
| The tool's code and actions | Remove `tools/wordpress_migration/`, its rock part and the `wp-*` actions in a normal pull request |

Keep the retained operator export and the consumer mapping for as long as
their agreed retention policy says.

## Troubleshooting

| `wp-status` says | Meaning | What to do |
|---|---|---|
| `idle`, no snapshots, after a deploy | The pod was recreated and its folder is empty | Fetch again; loads resume from the database |
| `interrupted` | The job's process ended without recording an outcome: the container restarted, the job was killed, or the disk filled up. `wp-status` adds a `hint`, and says so when under 2 GiB is free | Free space if the hint says the disk is full (`wp-cleanup`), then run the same action again; fetch and load both resume |
| `failed` | The job ended with an error. If the runner itself failed, `job` shows `runner error: ...` and the log holds the traceback | Read `log-tail` and the report; fix and run again |
| `free-bytes` is low | The container disk is filling up | `wp-cleanup keep-snapshots=1`, or `delete-exports=true` once files are copied off |
