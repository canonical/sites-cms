# Spec Delta

## Purpose

Enables operators to execute, monitor, stop, retrieve handoff artifacts from,
and clean up the WordPress-to-Wagtail blog migration on a Juju-deployed
`sites-cms` application without direct application CLI or interactive SSH
access.

## ADDED Requirements

### Requirement: Pinned unit execution
Migration actions SHALL run only on unit `<app>/0`. Invoking any migration
action on another unit SHALL fail immediately and name `<app>/0` as the
required target unit.

#### Scenario: Action run on a non-zero unit
- **GIVEN** a `sites-cms` deployment scaled to multiple units
- **WHEN** an operator runs `wp-fetch`, `wp-load`, `wp-verify`, `wp-status`,
  `wp-stop` or `wp-cleanup` on `sites-cms/1`
- **THEN** the action fails without modifying storage or the database and
  instructs the operator to run the action on `sites-cms/0`

#### Scenario: The refusal names the command to run
- **WHEN** an operator runs `wp-status` on `sites-cms/1`
- **THEN** the failure message ends with `juju run sites-cms/0 wp-status`

#### Scenario: Action run on unit zero
- **GIVEN** a ready `sites-cms` deployment with PostgreSQL integrated
- **WHEN** an operator runs a migration action on `sites-cms/0`
- **THEN** the action executes on `sites-cms/0` and includes the unit name
  in its result

### Requirement: Container-local migration working directory
The charm SHALL keep snapshots, resumable staging data, job logs, reports and
exports in a private working directory on the workload container's own
filesystem, owned by the workload user with mode `0700`, and SHALL NOT
require Juju storage. Contents SHALL be treated as lost when the pod is
recreated; actions SHALL detect this rather than fail obscurely.

#### Scenario: Working directory is created on first use
- **GIVEN** a ready `sites-cms/0` with no migration working directory
- **WHEN** an operator runs any migration action on `sites-cms/0`
- **THEN** the working directory and its subfolders exist, are owned by the
  workload user and are not readable by other users

#### Scenario: Pod recreated after a job started
- **GIVEN** a job had started on `sites-cms/0` and the pod was then recreated,
  for example by a charm refresh
- **WHEN** an operator runs `wp-status` on `sites-cms/0`
- **THEN** it reports that no job record or snapshot exists on this pod, so
  the operator knows to fetch again; a later load resumes from the records
  already committed in the database

#### Scenario: Load without a snapshot on the pod
- **GIVEN** no completed snapshot exists in the working directory
- **WHEN** an operator runs `wp-load` or `wp-verify` on `sites-cms/0`
- **THEN** the action fails before starting a job and says to run `wp-fetch`
  first

### Requirement: Asynchronous long-running actions
`wp-fetch`, `wp-load` and `wp-verify` SHALL validate inputs, launch the job
asynchronously inside the workload container and return immediately without
holding the unit's Juju hook lock. At most one migration job SHALL run on
the unit at a time.

#### Scenario: Long-running job does not block Juju hooks
- **WHEN** an operator starts `wp-fetch` or `wp-load` on `sites-cms/0`
- **THEN** the action returns immediately with a job identifier and `running`
  state while the job continues in the background, and Juju hooks on
  `sites-cms/0` remain responsive

#### Scenario: Concurrent job is rejected
- **GIVEN** a migration job is currently running on `sites-cms/0`
- **WHEN** an operator runs `wp-fetch`, `wp-load` or `wp-verify` on
  `sites-cms/0`
- **THEN** the new action fails with a message naming the active job and does
  not interrupt or corrupt the running job

#### Scenario: The job cannot be started
- **GIVEN** the container cannot start the job service and no outcome was
  recorded for the job
- **WHEN** an operator runs `wp-fetch`, `wp-load` or `wp-verify` on
  `sites-cms/0`
- **THEN** the action fails, instead of reporting the job as started, and no
  credentials file is left behind

#### Scenario: Two jobs start in the same second
- **GIVEN** a job ended within a second of starting
- **WHEN** an operator runs an action of the same kind again in that second
- **THEN** the new job has its own identifier, log, status and report, and the
  first job's are not overwritten

### Requirement: Job status, interruption detection, and stop
`wp-status` SHALL report the active or latest job's identifier, state
(`idle`, `running`, `succeeded`, `failed`, `stopped` or `interrupted`),
elapsed time, exit code, summary counts and blockers, recent log lines,
working-directory usage and free space, available snapshots and exact
`juju scp` paths for reports and exports. `wp-stop` SHALL terminate an
active job cleanly.

#### Scenario: Container restart interrupts an in-flight job
- **GIVEN** a migration job was running when its process ended without
  writing a completion state, while the job record remained on the pod
- **WHEN** an operator runs `wp-status` on `sites-cms/0`
- **THEN** `wp-status` reports state `interrupted` and indicates the job can
  be resumed by re-running the action

#### Scenario: An interrupted job on a nearly full disk
- **GIVEN** a job was interrupted and the working folder has under 2 GiB free
- **WHEN** an operator runs `wp-status` on `sites-cms/0`
- **THEN** the result's `hint` says the disk most likely filled up and to free
  space with `wp-cleanup` before running the action again

#### Scenario: The job runner itself fails
- **GIVEN** the job runner fails before or after the tool runs, for example
  when it cannot read its credentials file or the disk is full
- **WHEN** an operator runs `wp-status` on `sites-cms/0`
- **THEN** the job is reported `failed`, not `running` or `interrupted`, with
  the error in its record and the traceback in the job's log

#### Scenario: Stopping an active job
- **GIVEN** a migration job is running on `sites-cms/0`
- **WHEN** an operator runs `wp-stop` on `sites-cms/0`
- **THEN** the running process terminates cleanly and `wp-status` reports
  state `stopped`

### Requirement: WordPress credentials via Juju secrets
`wp-fetch` and `wp-verify` with `against-wordpress=true` SHALL accept
WordPress credentials only via a Juju secret URI (`wp-credentials`). The
charm SHALL resolve the secret solely for that migration job and SHALL NOT
expose WordPress credentials to the Gunicorn web process, persisted Pebble
plans, the working directory, logs or Juju action outputs.

#### Scenario: Missing or unreadable secret
- **WHEN** an operator runs `wp-fetch` without `wp-credentials` or with a
  secret URI the charm cannot access
- **THEN** the action fails before starting a job and does not print any
  secret values

#### Scenario: Web service stays isolated from WordPress credentials
- **GIVEN** `wp-fetch` is started with a valid `wp-credentials` Juju secret
- **WHEN** the charm launches the migration job
- **THEN** the Gunicorn service environment and the persisted Pebble plan do
  not contain `WORDPRESS_USERNAME` or `WORDPRESS_APPLICATION_PASSWORD`, and
  the temporary credential file is removed once read by the job

### Requirement: Inline inputs and single-file archive handoff
Small operator inputs (`exceptions` JSON and `ids` lists) SHALL be accepted
directly as action parameters. When `wp-verify` runs with `export=true`, it
SHALL package the verified operator archive directory into a single `.tar.gz`
bundle in the working directory alongside the consumer mapping file. Private
archives SHALL NOT be served over HTTP or returned in Juju action results.

#### Scenario: Final verification produces downloadable handoff bundles
- **GIVEN** a loaded full snapshot on `sites-cms/0`
- **WHEN** an operator runs `wp-verify` with `export=true`,
  `environment=production` and optional inline `exceptions`
- **THEN** the verified `wordpress-archive-<time>.tar.gz` (containing
  `export.json` and `SHA256SUMS`) and `consumer-mapping-production.json`
  are written in the working directory and `wp-status` outputs their exact
  `juju scp --container django-app` copy commands

### Requirement: Shared PostgreSQL schema lifecycle and cleanup
`wp-load` and `wp-verify` SHALL connect through the charm's existing
PostgreSQL integration. `wp-cleanup` SHALL support pruning old snapshots,
deleting reports and exports from the working directory, and dropping only the
`wordpress_migration` schema when given an explicit confirmation value,
without affecting CMS tables or web access.

#### Scenario: Pruning old snapshots to reclaim storage
- **GIVEN** multiple completed snapshots on `sites-cms/0`
- **WHEN** an operator runs `wp-cleanup` with `keep-snapshots=2`
- **THEN** only the two newest completed snapshots are kept and older ones
  are deleted without affecting an active job or the CMS database

#### Scenario: Dropping the job schema requires explicit confirmation
- **WHEN** an operator runs `wp-cleanup` with `drop-schema=true` without the
  required confirmation string
- **THEN** the action fails and leaves the `wordpress_migration` schema
  untouched

#### Scenario: Dropping the job schema preserves CMS content
- **GIVEN** imported blog posts exist alongside the `wordpress_migration`
  schema
- **WHEN** an operator runs `wp-cleanup` with `drop-schema=true` and the
  required confirmation string
- **THEN** only the `wordpress_migration` schema is dropped and all CMS
  tables and web requests continue working normally

### Requirement: Web service remains independent of migration operations
Deploying, migrating, restarting or serving `sites-cms` SHALL NOT start any
migration job, create the `wordpress_migration` schema or require WordPress
credentials.

#### Scenario: Fresh deployment without migration activity
- **WHEN** `sites-cms` is deployed and integrated with PostgreSQL without
  creating any WordPress secret or running any `wp-*` action
- **THEN** the charm reaches active status, serves the health check and
  Wagtail admin, does not start the migration service and does not create the
  `wordpress_migration` schema
