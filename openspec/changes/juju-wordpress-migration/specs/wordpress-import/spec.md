# Spec Delta

## ADDED Requirements

### Requirement: Configurable upload download hosts and unreachable host skipping
Fetching SHALL limit file downloads to listed approved hosts (`--download-hosts`)
and, only when asked (`--skip-unreachable-hosts`), skip a host for the rest of
the fetch after 3 files in a row fail to connect or time out. An answer from the
host restarts the count. The WordPress API's own host SHALL NOT be skipped.
Files not downloaded SHALL be recorded in `missing_files` and counted when the
fetch ends, without failing it.

#### Scenario: Restricted download hosts skip blocked upload domains immediately
- **GIVEN** a post contains a loose upload URL on `ubuntu.com/wp-content/uploads/`
  that does not match any WordPress media library item
- **WHEN** `fetch` runs with `--download-hosts admin.insights.ubuntu.com`
- **THEN** `fetch` makes no request to `ubuntu.com`, records the URL in
  `missing_files`, completes the snapshot, and `load` leaves any unavailable
  featured image or author photo unset while recording missing body media as
  outstanding

#### Scenario: A host is skipped after three files in a row fail
- **GIVEN** loose uploads on `blog.ubuntu.com/wp-content/uploads/` that the
  environment cannot reach
- **WHEN** `fetch` runs with `--skip-unreachable-hosts`
- **THEN** the first three files fail at the network level, every later file on
  that host is recorded as `host unreachable` without a request, and files on
  other hosts keep downloading

#### Scenario: A short network failure does not condemn a host
- **GIVEN** `fetch` runs with `--skip-unreachable-hosts`
- **WHEN** a file fails to connect, then the same host answers (with a file, or
  with a 404), and another file fails later
- **THEN** the host is still used, because failures were not three in a row

#### Scenario: The WordPress API host is never skipped
- **GIVEN** `fetch` runs with `--skip-unreachable-hosts` and the API host, which
  also serves the media library, fails to connect for several files in a row
- **WHEN** later files on that host are requested
- **THEN** each is still attempted

#### Scenario: Skipping is off unless asked for
- **WHEN** `fetch` runs without `--skip-unreachable-hosts`
- **THEN** no host is skipped, whatever the failures

#### Scenario: Missing files are counted
- **WHEN** a fetch ends with files not downloaded
- **THEN** its last output line gives their number and reasons, for example
  `Files not downloaded: 41 (38 host unreachable, 3 HTTP 404)`

## MODIFIED Requirements

### Requirement: Migration completion is independent of tool removal
Completion SHALL depend on the final reconciliation, resolution of blockers,
verified handoff and sign-off. Imported content and handed-off website filters
SHALL work with the tool present but idle or absent. Neither removing the
tool nor archiving the OpenSpec change SHALL activate, finish or reverse
the import. Revoking WordPress job credentials or dropping the job-owned
`wordpress_migration` schema SHALL NOT revoke access needed by the CMS,
including when the job runs through the CMS's shared Juju PostgreSQL
integration.

#### Scenario: Same result with and without the tool
- **GIVEN** a verified staging import and a handed-off legacy tag mapping
- **WHEN** Wagtail restarts first with the tool idle, then with its code,
  WordPress credentials and tracking tables unavailable
- **THEN** editors can open, edit and publish the article in both cases;
  media loads, categories and ordered tags survive, and the same legacy
  tag filter returns the same article IDs
