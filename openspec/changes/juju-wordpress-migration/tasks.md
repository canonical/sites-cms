# Tasks

## 1. Migration CLI extensions (download-host control, runner wrapper, cleanup)

- [x] 1.1 Add `--download-hosts` and `--skip-unreachable-hosts` support to `tools/wordpress_migration/http.py`, `fetch.py`, and `cli.py`, ensuring excluded hosts make no network request, an opted-in skip applies only after 3 files in a row fail (reset by any answer, never for the API host), and both are recorded in `missing_files`; verify with unit tests in `tools/wordpress_migration/tests/test_http.py`, `test_fetch.py`, and `test_cli.py` via `uv run pytest tools/wordpress_migration/tests -q`.
- [x] 1.2 Add `tools/wordpress_migration/runner.py` to execute `fetch`/`load`/`verify` with a `/dev/shm` secret file (loaded and immediately unlinked), stream logs to `output.log`, write atomic `status.json` summaries, and tarball verified `wordpress-archive-<time>/` directories into `wordpress-archive-<time>.tar.gz`; verify with unit tests covering success, failure, secret cleanup, and tarball integrity via `uv run pytest tools/wordpress_migration/tests -q`.
- [x] 1.3 Add a schema-drop helper in `tools/wordpress_migration/store.py` (`DROP SCHEMA IF EXISTS wordpress_migration CASCADE`) and document the new CLI flags in `docs/development.md`; verify with PostgreSQL tests in `tools/wordpress_migration/tests/test_store.py` confirming CMS tables remain intact after dropping the schema.

## 2. Rock packaging

- [x] 2.1 Update `rockcraft.yaml` to add a part staging `tools/__init__.py` and `tools/wordpress_migration/` (excluding `tests/` and `__pycache__/`) into `/django/tools/` owned by `584792:584792`, without modifying `sites_cms/` or `INSTALLED_APPS`; verify `rockcraft expand-extensions` shows the staged part and `rockcraft pack` succeeds with `PYTHONPATH=/django/app:/django python3 -m tools.wordpress_migration --help` working inside the rock.

## 3. Charm Juju migration actions

- [x] 3.1 Declare the `wp-fetch`, `wp-load`, `wp-verify`, `wp-status`, `wp-stop`, and `wp-cleanup` actions with their parameters in `charm/charmcraft.yaml`, keeping `extensions: [django-framework]` and adding no Juju storage; verify `charmcraft expand-extensions` succeeds and existing unit tests pass.
- [x] 3.2 Implement the pinned-unit (`<app>/0`) guard, container-local working directory (`/var/lib/wp-migration`, `_daemon_`, `0700`) creation, refusing `wp-load`/`wp-verify` when no completed snapshot exists, Juju secret resolution to `/dev/shm`, and asynchronous Pebble layer (`wordpress-migration`, `startup: disabled`) launch/status/stop handling in `charm/src/charm.py`, inheriting non-WP env vars from the `django` Pebble service without exposing WP credentials to Gunicorn or `pebble plan`; verify with charm unit tests in `charm/tests/unit/test_charm.py` covering unit-0 enforcement, concurrent-job rejection, secret isolation, `interrupted` state detection, and `wp-stop` via `(cd charm && uvx tox -e unit)`.
- [x] 3.3 Implement `wp-cleanup` in `charm/src/charm.py` (snapshot pruning with `keep-snapshots`, export/report removal, and confirmed `drop-schema`) and update `docs/runbooks/wordpress-blog-migration.md` with the complete JAAS `juju run` / `juju scp` / `wp-cleanup` procedure, CI deploy-pause warning, and PS7 unreachable-host guidance; verify `wp-cleanup` unit tests pass via `(cd charm && uvx tox -e unit)` and review the runbook against every action parameter.

## 4. End-to-end integration and quality checks

- [x] 4.1 Add `charm/tests/integration/test_migration.py` to verify against a real `postgresql-k8s` (`16/stable`) deployment that a fresh deploy creates no `wordpress_migration` schema, `wp-load` creates the schema and imports a test snapshot, `wp-status` reports completion and `juju scp` paths, `wp-verify` writes a verified export tarball and consumer mapping, and `wp-cleanup` drops only `wordpress_migration` while `/_status/check` and Wagtail admin keep returning 200; verify via `(cd charm && uvx tox -e integration -- ...)`.
- [x] 4.2 Run `make lint`, `make test`, `make check-migrations`, and `(cd charm && uvx tox -e unit)` and confirm all checks pass with zero deprecation warnings or uncommitted lockfile drift.

## 5. Review follow-ups

- [x] 5.1 Make host skipping safe: opt-in (`skip-unreachable-hosts` default false), 3 failures in a row, reset on any answer, API host protected, real `requests` timeouts (`ConnectTimeout`) counted and retried, and a "Files not downloaded" line at the end of `fetch`; verify with `uv run pytest tools/wordpress_migration/tests/test_http.py tools/wordpress_migration/tests/test_fetch.py tools/wordpress_migration/tests/test_cli.py -q`.
- [x] 5.2 Make the runner always leave a final state: failures of its own recorded as `failed` with the traceback in `output.log`, a short in-place status when the disk is full, and a `hint` from `wp-status` for `interrupted` jobs that names a full disk; verify with `test_runner.py` (crash, full disk) and the charm's `test_migration.py` hint tests.
- [x] 5.3 Declare `beautifulsoup4` and `requests` as regular dependencies, remove the `wordpress-migration` group, and update the Makefile, CI, docs and integration test; verify `make lock` changes no versions and `uv sync --locked` plus `make test` pass.
- [x] 5.4 Show the real command in the unit-0 refusal (`juju run sites-cms/0 wp-status`, not `wp_status_action`); verify with the charm unit test asserting the full message.
- [x] 5.5 Address review comments on PR #8: list snapshots without measuring the folder (`workdir snapshots`), give job IDs a random suffix, and report a job that never started as a failure; verify with the four new charm unit tests (each fails on the old code) and `test_workdir.py`.
