# Proposal

## Why

The WordPress migration tool (`tools/wordpress_migration/`) currently runs only from a local checkout against a directly reachable database, and is not packaged in the production rock or exposed by the charm. Once `sites-cms` is deployed to staging and production via Juju/JAAS (e.g., PS7), operators have no direct app CLI access and must run, monitor, verify, export, and clean up the entire WordPress-to-Wagtail blog migration through Juju.

## What Changes

- **Package the migration tool in the rock** (`rockcraft.yaml`): stage `tools/wordpress_migration/` (excluding tests) into the production rock alongside `/django/app/`, without importing it from `sites_cms/`, adding it to `INSTALLED_APPS`, or loading it in Gunicorn.
- **Container-local migration working directory**: the charm keeps `extensions: [django-framework]` (which forbids Juju `storage` and container mounts) and creates `/var/lib/wp-migration` on the `django-app` container's own filesystem for snapshots, resumable `.staging/` state, job logs, JSON reports, consumer mappings, and tarballed operator exports. The directory does not survive pod recreation (for example `juju refresh` on every merge to `main`), so operators pause deploys during runs and copy artifacts off promptly.
- **Pinned-unit asynchronous Juju actions** (`charm/charmcraft.yaml`, `charm/src/charm.py`): expose `wp-fetch`, `wp-load`, `wp-verify`, `wp-status`, `wp-stop`, and `wp-cleanup` actions pinned to unit `sites-cms/0` (other units reject with a clear pointer to `sites-cms/0`). Long-running `fetch`, `load`, and `verify` jobs run asynchronously in a dedicated Pebble service (`startup: disabled`) so 20-hour runs never block the unit's Juju hook queue and survive operator disconnects.
- **Juju secret handling for WordPress credentials**: pass WordPress credentials to `wp-fetch` and `wp-verify` via a Juju 3 user secret URI (`wp-credentials=secret:...`), materialized only for that job in RAM (`/dev/shm`, `0600`, unlinked on read) and never exposed to Gunicorn, `pebble plan`, the working directory, or Juju action history.
- **Artifact retrieval without interactive SSH**: small inputs (`exceptions.json`, post ID lists) pass inline via action parameters; `wp-status` returns structured summaries, working-directory usage, snapshot lists, log tails, and exact `juju scp --container django-app` commands for pulling full JSON reports, `consumer-mapping-<env>.json`, and the single-file tarballed `wordpress-archive-<time>.tar.gz`.
- **Configurable download hosts / fast-skip of unreachable upload hosts** (`tools/wordpress_migration/`): add a `--download-hosts` option (and an opt-in `--skip-unreachable-hosts`, after 3 files in a row fail, never for the API host) on `fetch` so environments such as PS7 where `insights.ubuntu.com`, `blog.ubuntu.com`, or `ubuntu.com` are unreachable skip those loose upload URLs cleanly without hours of retry timeouts, leaving unavailable assets empty/reported as `outstanding`.
- **Shared PostgreSQL relation (DB-1)**: reuse `sites-cms`'s existing `postgresql` integration for migration runs, verify `CREATE SCHEMA wordpress_migration` and `DROP SCHEMA wordpress_migration CASCADE` against real `postgresql-k8s` 16/stable in charm integration tests, and provide `wp-cleanup` to prune snapshots, remove exports, and drop the schema without direct `psql` access.
- **Declare the tool's libraries**: `beautifulsoup4` and `requests` become regular dependencies in `pyproject.toml` (the `wordpress-migration` group is removed), because the production image runs the tool and had relied on Wagtail to bring them in. Locked versions do not change.
- **Updated runbook & tests**: replace the "still open" execution placeholder in `docs/runbooks/wordpress-blog-migration.md` with the complete Juju/JAAS procedure, and add unit and integration tests for the new CLI options, runner wrapper, and charm actions.

Not in this change: CMS media object storage / `assets.ubuntu.com` Django storage backend (Task A4 — remains a hard prerequisite before real staging/production `wp-load`), private S3 storage for migration artifacts, the website compatibility/delivery API, and URL redirects.

## Capabilities

### New Capabilities

- `juju-migration-operations`: running, monitoring, stopping, retrieving handoff artifacts from, and cleaning up the WordPress migration asynchronously on a Juju-deployed `sites-cms` charm using a container-local working directory and Juju secrets.

### Modified Capabilities

- `wordpress-import`: allow restricting upload download hosts, and opt in to skipping a host after 3 files in a row fail (never the API host), during `fetch` so blocked hosts fail fast without multi-hour retry storms while leaving unavailable featured images/author photos empty and body media recorded as outstanding; clarify that under a shared Juju PostgreSQL integration, revoking job access means revoking the WordPress secret and dropping the job schema without affecting CMS database access.

## Impact

- `rockcraft.yaml`: adds a part staging `tools/wordpress_migration/` (excluding `tests/`) into `/django/tools/`.
- `charm/charmcraft.yaml`, `charm/src/charm.py`: adds `wp-fetch`, `wp-load`, `wp-verify`, `wp-status`, `wp-stop`, and `wp-cleanup` actions and Pebble-supervised async execution, keeping `extensions: [django-framework]` with no Juju storage.
- `tools/wordpress_migration/`: adds `--download-hosts` / unreachable-host fast-skip on `fetch`, a lightweight job runner wrapper (`runner.py` for `status.json`, log streaming, secret-file cleanup, and export tarballing), and a schema-drop helper for `wp-cleanup`.
- `pyproject.toml`, `uv.lock`, `requirements.txt`, `Makefile`, `.github/workflows/pr.yaml`: the tool's two libraries move into the regular dependencies; the `--group wordpress-migration` option is gone.
- `charm/tests/unit/`, `charm/tests/integration/`, `tools/wordpress_migration/tests/`: unit tests for all new CLI/runner/charm behaviors plus a real `postgresql-k8s` integration test verifying `CREATE SCHEMA` / `wp-load` / `wp-verify` / `wp-cleanup`.
- `docs/runbooks/wordpress-blog-migration.md` and `docs/development.md`: updated for Juju/JAAS execution, `juju scp` handoff, snapshot pruning, the deploy pause and prompt artifact copy that container-local storage requires, and cleanup.
- Production execution remains blocked on Task A4 (CMS media storage wired into Django `STORAGES["default"]`).
