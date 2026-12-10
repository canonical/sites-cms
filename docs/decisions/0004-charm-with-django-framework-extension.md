# 4. The charm uses Charmcraft's django-framework extension

Date: 2026-11-25 · Status: accepted

## Decision

The Juju charm lives in `charm/` in this repository. It is generated from
Charmcraft's `django-framework` profile and runs the rock from decision
0003. `src/charm.py` adds only the WordPress migration actions
(`src/migration.py`) to the `paas-charm` Django charm.

The charm libraries that `charmcraft pack` downloads into `charm/lib/` are
not committed.

## Why

The extension gives us, without our own charm code: database
integrations, migrations on start, ingress, the secret key, the
`create-superuser` action, and logs and metrics for the observability
stack. Keeping the charm next to the app keeps a settings change and the
charm change that needs it in one pull request.

The libraries are third-party code that the extension declares and
Charmcraft fetches on every pack. Committing them would add code we do not
review.

## Consequences

Only PostgreSQL is integrated. Other integrations the app may need are added to `charmcraft.yaml` when the app supports them.

The extension rejects a `storage` section and any change to the `containers` section (Charmcraft 4.5.1), so the charm cannot attach a Juju volume. The migration actions keep their working files on the container's own disk, which a pod replacement erases. Adding a volume would mean replacing the extension with its expanded YAML. The migration's behaviour and this trade-off are in `openspec/changes/juju-wordpress-migration/`.
