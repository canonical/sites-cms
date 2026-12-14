# Design

## Context

See `proposal.md` for motivation. Key codebase and environment constraints:

- `rockcraft.yaml` uses the `django-framework` extension (`ubuntu@24.04`, Python 3.12, run-user `_daemon_` uid `584792`) and currently stages only `sites_cms/` into `/django/app/`. `tools/wordpress_migration/` is absent from the rock, though its runtime dependencies (`beautifulsoup4`, `requests`) are already present in `requirements.txt` via Wagtail.
- `charm/charmcraft.yaml` uses `django-framework` (`paas-charm==1.12.3`) with only `postgresql` (`postgresql_client`) required. Before this change `charm/src/charm.py` added no code to `paas_charm.django.Charm`.
- Operators run `juju run` directly against JAAS on multi-unit Kubernetes deployments (e.g. PS7). No private S3 bucket is available for migration snapshots or exports, and interactive `juju ssh` is avoided.
- Full WordPress snapshots (~10,844 posts, ~9,687 media items, 390 users) and full loads can run for up to ~20 hours and require ~20–30 GB of private working disk.
- `.github/workflows/deploy.yaml` runs `juju refresh` on every push to `main`, which rolls pods.
- From PS7, `insights.ubuntu.com/wp-content/uploads/`, `blog.ubuntu.com/wp-content/uploads/`, and `ubuntu.com/wp-content/uploads/` may be unreachable; media library items already resolve to `admin.insights.ubuntu.com/wp-content/uploads/`, but unmatched loose uploads can hit those hosts.
- CMS media storage (Task A4 — S3 or `assets.ubuntu.com` wired into Django `STORAGES["default"]`) is a separate prerequisite and remains required before real staging/production loads.

## Goals / Non-Goals

**Goals:**
- Run the entire migration runbook (`fetch`, `load --dry-run`, `load`, `verify`, daily catch-ups, final handoff, and cleanup) through Juju actions on `sites-cms` without direct app CLI or interactive SSH.
- Survive multi-hour runs (up to ~20 hours), operator disconnects, and pod restarts cleanly without blocking Juju hooks.
- Keep migration execution deterministic across multi-pod deployments and keep snapshots, reports, and exports out of Juju's action results database and off public CMS HTTP endpoints.
- Keep Gunicorn and `sites_cms/` free of migration imports, WordPress credentials, and migration-startup coupling.

**Non-Goals:**
- Implementing Task A4 (CMS media storage backend).
- Building a separate migration charm or requiring private S3 for migration artifacts.
- Serving reports or archives over Wagtail HTTP endpoints.

## Decisions

### 1. Actions on the `sites-cms` charm (Topology A) + tool packaged in the rock

Add a `rockcraft.yaml` part that stages `tools/__init__.py` and `tools/wordpress_migration/` (excluding `tests/` and `__pycache__/`) into `/django/tools/` owned by `584792:584792`. Keep `sites_cms/` free of any imports from `tools/`. Migration jobs invoke Python with `PYTHONPATH=/django/app:/django`.

*Why:* Code revision and Django/Wagtail model compatibility with the deployed CMS are guaranteed automatically because the charm and rock deploy by digest together. No second charm needs to be built, tested, or version-locked in CI.

*Alternative considered:* A separate `sites-cms-migration` charm (`scale=1`). Rejected to avoid maintaining a second charm, coordinating rock digests across two Juju apps, and resolving cross-relation PostgreSQL table ownership between two separate `postgresql_client` users.

### 2. Container-local working directory pinned to unit `sites-cms/0`

Keep `extensions: [django-framework]` and store everything in `/var/lib/wp-migration` on the `django-app` container's own filesystem. Pin all `wp-*` actions to `<app>/0` (`self.unit.name == f"{self.app.name}/0"`). Any `wp-*` action invoked on another unit fails fast and directs the operator to `<app>/0`.

```text
  /var/lib/wp-migration/   (owned by _daemon_:_daemon_, mode 0700)
    snapshots/             (.staging/ for resume + <timestamp>-<mode>/)
    jobs/<job-id>/         (status.json, output.log, inline inputs)
    reports/               (load-<job-id>.json, verify-<job-id>.json)
    exports/               (wordpress-archive-<time>.tar.gz,
                            consumer-mapping-<env>.json)
```

Before every action, the charm creates `/var/lib/wp-migration` and its subdirectories through Pebble (which runs as root in the sidecar container) owned by `_daemon_:_daemon_` with mode `0700`. The rock's `/var/lib` is root-owned, so the workload user cannot create it alone.

The directory is the container's writable layer. It survives the Gunicorn service restarting, but not the container or pod being recreated: `juju refresh` (run by CI on every merge to `main`), a node drain, an eviction, or a container crash. A recreated pod starts with an empty directory, so `wp-status` reports `idle` with no snapshots, and `wp-load` / `wp-verify` refuse to start until `wp-fetch` has run again. Load progress lives in PostgreSQL, so a load after a re-fetch only applies what is still outstanding.

*Why:* Charmcraft's `django-framework` extension (Charmcraft 4.5.1, `charmcraft/extensions/app.py`) rejects a top-level `storage` key and any change to `containers`, so a Juju PVC would require replacing the extension with its expanded YAML. The team chose to keep the extension and accept non-persistent working data, managed by pausing deploys during runs and copying artifacts off promptly.

*Why unit 0:* every unit has its own container filesystem. Unit 0 is a stable name for the operator to target; `sites-cms/leader` can move to another unit, whose directory is empty.

*Alternatives considered:*
- Inline the expanded extension YAML and add a 30 GB `migration-data` PVC. Rejected by the team for now: it means owning about 145 lines of generated YAML and keeping them in step with Charmcraft and paas-charm. It remains the upgrade path if lost runs become a problem.
- A separate migration charm with its own PVC. Rejected for the same reasons as in decision 1.

### 3. Asynchronous Pebble-supervised job execution

Long-running actions (`wp-fetch`, `wp-load`, `wp-verify`) never block the Juju hook queue. Instead:

```text
  juju run sites-cms/0 wp-load ...
     |
     v  (returns in ~2s; hook lock released)
  Charm validates unit-0, readiness, no running job, inputs/secrets
     |
     +--> Writes job metadata + inline inputs to the working directory
     +--> If WP secret given: writes 0600 env file to /dev/shm/<job-id>.env
     +--> Adds/updates Pebble layer "wordpress-migration"
     |    (startup: disabled, on-success: ignore, on-failure: ignore,
     |     command: python3 -m tools.wordpress_migration.runner ...)
     +--> container.start("wordpress-migration")
     +--> Returns {job-id, unit, state: "running", log-path, ...}
```

A dedicated Pebble layer named `"wordpress-migration"` sits alongside `paas-charm`'s `"django"` layer:
- Because `startup: disabled`, `paas-charm`'s normal `replan()` calls on `config-changed` / `relation-changed` never start or stop the migration service.
- The runner inherits Django's non-WP runtime environment (`POSTGRESQL_DB_CONNECT_STRING`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_BASE_URL`, media storage vars, proxy vars) from `container.get_plan().services["django"].environment` at launch time.
- `tools/wordpress_migration/runner.py` runs the tool as a child process:
  1. Immediately loads and unlinks any `/dev/shm/<job-id>.env` file (and removes it in `finally:`).
  2. Writes atomic `status.json`, falling back to rewriting a short record in place when the disk is full, and recording any failure of its own as `failed` with the traceback in `output.log` (`job_id`, `command`, `unit`, `started_at`, `finished_at`, `exit_code`, `report_path`, `export_archive_path`, `mapping_path`, `summary`, `blockers_count`).
  3. Streams logs to `jobs/<job-id>/output.log`. A job ID is `<command>-<UTC time>-<4 random hex>`, so two jobs started in the same second never share a folder, log or report.
  4. On `verify --export-dir`, verifies `export.json` exists and writes `wordpress-archive-<time>.tar.gz` atomically into `/var/lib/wp-migration/exports/` (removing the unpacked directory or keeping it clean per disk budget).
- `wp-status` reconciles `latest/status.json` with `container.get_service("wordpress-migration").is_running()`:
  - Running service -> `running` + elapsed time + log tail.
  - Inactive service + `finished_at` set -> `succeeded` (`exit_code == 0`), `failed` (`exit_code != 0`), or `stopped` (if stopped via `wp-stop`).
  - Inactive service + `finished_at` null -> `interrupted` (pod restarted or OOMKilled mid-run; operator re-runs to resume via `.staging/progress.json` or PostgreSQL per-object commits). The result carries a `hint`, which blames the disk when under 2 GiB is free.
- Pebble reports a job that ends within a second as a failed start (`ChangeError`). The charm treats that as success only when the runner recorded that job's outcome, and reports it. Otherwise the job never ran: the action fails and the credentials file is removed.
- Snapshot names come from `workdir snapshots`, which does not measure the folder. Only `wp-status` runs `workdir summary`, which totals sizes, so starting a load or verify stays cheap on a 30 GB folder.
- `wp-stop` calls `container.stop("wordpress-migration")`, updates `status.json` to `stopped`, and cleans up any leftover `/dev/shm` env file.

*Alternative considered:* Synchronous `pebble.exec(...).wait_output()`. Rejected because a 20-hour run blocks the unit's Juju hook queue (freezing config/upgrade/relation events) and drops when the operator's JAAS client disconnects or times out.

### 4. WordPress credentials via Juju 3 user secrets

`wp-fetch` and `wp-verify` (when `against-wordpress=true`) accept a `wp-credentials` parameter holding a Juju secret URI (`secret:...`) containing `username`, `application-password`, and optional `api-url`.

The charm fetches the secret via `self.model.get_secret(id=...)`, writes it to a `0600` file in `/dev/shm` (RAM-only tmpfs, never in the working directory), and passes `--secret-file /dev/shm/<job-id>.env` to `runner.py`, which reads it into `os.environ` and immediately unlinks the file.

*Why:* Juju action history only records the opaque secret URI, never the password; Gunicorn and `pebble plan` never receive WordPress credentials; revoking access after sign-off is a single `juju remove-secret`.

*Alternative considered:* Charm config options. Rejected because `paas-charm` exports user-defined config straight into Gunicorn's environment as `DJANGO_*` variables, and plain-text action parameters persist in Juju task history.

### 5. Artifact transfer without S3 or interactive SSH

- **Small inputs** (`exceptions` JSON string, `ids` comma/newline-separated string) pass inline as action parameters; the charm validates JSON/IDs before launching and writes them into the job directory.
- **Summaries** (counts, blocker count, top blockers, working-directory usage and free space, snapshot list, log tail) return directly from `wp-status`.
- **Full JSON reports, `consumer-mapping-<env>.json`, and `wordpress-archive-<time>.tar.gz`** stay in the working directory (`0700`) and are pulled via single-command `juju scp --container django-app sites-cms/0:<path> .` printed verbatim by `wp-status`.

*Why:* Juju's controller database is unsuitable for 30–50 MB payloads and retains action history (which must not hold private posts or 390 author emails), and `wordpress-archive` forbids serving exports over CMS HTTP endpoints.

### 6. Shared PostgreSQL relation (DB-1) & `wp-cleanup`

Migration runs connect using `sites-cms`'s existing `POSTGRESQL_DB_CONNECT_STRING`. `wp-cleanup` runs synchronously (fast) on `sites-cms/0` when no job is active and supports:
- `keep-snapshots=<int>`: deletes oldest completed snapshots beyond the newest `N` (never touches `.staging/` if active).
- `delete-exports=true`: deletes reports and exports from the working directory after operators verify their local/retained copies.
- `drop-schema=true` with mandatory `confirm="DROP wordpress_migration"`: runs `DROP SCHEMA IF EXISTS wordpress_migration CASCADE;` on the CMS database, leaving all CMS tables and web access untouched.

Charm integration tests (`charm/tests/integration/test_migration.py`) execute a real `wp-load`, `wp-verify`, and `wp-cleanup drop-schema=true` against `postgresql-k8s` (`16/stable`) to prove `CREATE SCHEMA` and `DROP SCHEMA` privileges work with the default `postgresql_client` role.

### 7. Configurable download hosts and opt-in skipping of unreachable hosts

Extend `tools/wordpress_migration/http.py`, `fetch.py`, and `cli.py`:
- Add `--download-hosts` (comma-separated hostnames, exposed on `wp-fetch` as `download-hosts`): filters `APPROVED_DOWNLOADS` to the intersection of approved locations and configured hosts (never expanding beyond `APPROVED_DOWNLOADS`). Any file on an excluded host is recorded in `missing_files` with reason `"host excluded"` without making a network request. This is the deterministic option when the operator knows what the pod cannot reach.
- Add `--skip-unreachable-hosts` (exposed on `wp-fetch` as `skip-unreachable-hosts`, **off by default**). `Downloader` counts, per host, files in a row that fail at the network level after their retries; at 3 it adds the host to `unreachable_hosts`, and later files on it return `reason="host unreachable"` without a request. Any answer from the host (a file, a 404, a 403) restarts the count. The API origin's host is passed in as protected and is never skipped, because it also serves the whole media library.
- Network failures are classified with `isinstance`, not by exception name. `requests` raises `ConnectTimeout` for a dropped connection, which matched neither `Timeout` nor `ConnectionError` and so was neither retried nor counted.
- `fetch` ends by printing how many files were not downloaded and why, read from the manifest (not by re-verifying the snapshot).
- Existing `load` and `verify` semantics stay unchanged: unavailable featured images and author photos remain empty (`None`); missing body media stays recorded in `record.outstanding` and appears in `verify` (waivable via `exceptions.json` for live posts).

*Why:* On PS7, `insights.ubuntu.com`, `blog.ubuntu.com`, and `ubuntu.com` may be blocked. Without host filtering or skipping, each loose upload on a blocked host waits about 65 s over 5 attempts, adding hours to `fetch`.

*Why off by default, and 3 in a row:* the first version skipped a host after a single file failed, and was on by default. One timeout on `admin.insights.ubuntu.com` would then have skipped every remaining media file for the whole fetch, and the snapshot would still have completed, leaving thousands of missing images to surface later as verify blockers. Requiring three failures in a row, resetting on any answer, and protecting the API host removes that failure; keeping it opt-in leaves `download-hosts` as the first choice.

*Dependencies:* `beautifulsoup4` and `requests` are regular dependencies in `pyproject.toml`. The tool runs inside the production image, which is built from `requirements.txt`, and had been relying on Wagtail to bring them in. The `wordpress-migration` dependency group is removed; versions did not change.

## Risks / Trade-offs

- [A pod recreation (CI `juju refresh` on every merge to `main`, node drain, eviction, container crash) deletes snapshots, staging files, reports and unretrieved exports] -> Pause merges to `main` (or the deploy workflow) for the whole of each run and until artifacts are copied off with `juju scp`; after a loss, re-run `wp-fetch`, and `wp-load` only applies what PostgreSQL still records as outstanding.
- [Heavy `wp-load` shares CPU/RAM on `sites-cms/0` with Gunicorn] -> Monitor pod resource usage during staging rehearsal and raise K8s pod limits if needed before production load; other units (`sites-cms/1+`) remain unaffected.
- [`postgresql-k8s` 16/stable might restrict `CREATE SCHEMA` on default `postgresql_client` role] -> Caught early by running a real `wp-load` + `wp-cleanup` test in `charm/tests/integration/test_charm.py` before PS7 rollout.
- [A full snapshot (~20–30 GB) exceeds the pod's ephemeral-storage limit or node disk, and Kubernetes evicts the pod] -> Check the PS7 pod's ephemeral-storage limit and node free disk before a full fetch; `wp-status` reports used and free space; `wp-cleanup keep-snapshots=1` prunes catch-up snapshots. If space is insufficient, move to the inlined-extension PVC alternative in decision 2.
- [Skipping hides a real outage on a non-API host (for example `gravatar.com` is down for 3 files in a row, so author photos are skipped)] -> Opt-in only; the skip is logged and the fetch's last line counts missing files by reason; a later `wp-fetch mode=since` or a repeat fetch retries them.
- [Loose uploads on blocked PS7 hosts become `verify` blockers on live posts] -> Documented in the runbook: operators either inspect and waive accepted items via `exceptions.json` or run `fetch` from an environment with upload-host access if those loose files must be recovered.

## Migration Plan

1. Implement and test the tool extensions (`--download-hosts`, `--skip-unreachable-hosts`, `runner.py`, schema drop helper) with `make test` and `make lint`.
2. Update `rockcraft.yaml` and `charm/` (`charmcraft.yaml`, `src/charm.py`), and verify with charm unit tests and a full MicroK8s + `postgresql-k8s` integration test.
3. Confirm Task A4 (CMS media storage) is deployed and verified on staging.
4. Rehearse full workflow on PS7 staging using JAAS (`wp-fetch mode=sample` -> `wp-load dry-run=true` -> `wp-load` -> `wp-verify`, then full snapshot + `juju scp` + independence check + `wp-cleanup`).
5. Execute production migration following the updated `docs/runbooks/wordpress-blog-migration.md`.
6. Rollback of any migration run uses the paired `postgresql-k8s` database backup and Task A4 media storage backup taken before the run; rolling back the charm/rock reverts to the previous commit via `.github/workflows/deploy.yaml`.
