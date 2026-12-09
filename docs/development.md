# Development

## What you need

- [Docker](https://docs.docker.com/get-docker/), for the database only.
- [uv](https://docs.astral.sh/uv/getting-started/installation/). It installs
  the right Python and every dependency for you.

The app runs directly on your machine, not in a container. Your editor can
use `.venv` as it is.

## First run

```bash
make setup
make run
```

Open http://localhost:8000/admin/ and sign in as `admin` / `admin`.

`make setup` installs dependencies, starts PostgreSQL, creates the tables,
creates the local admin user and loads sample content. It is safe to run
again.

## Commands

| Command | What it does |
|---|---|
| `make setup` | Everything needed after a fresh clone |
| `make run` | Starts the server on port 8000. It restarts itself when you save a file |
| `make seed` | Loads sample content: a blog index, terms, authors and posts. Safe to run again |
| `make test` | Runs the tests |
| `make lint` | Checks code style |
| `make format` | Fixes code style |
| `make check-migrations` | Fails if you changed a model and forgot the migration |
| `make check-deploy` | Runs Django's deployment checks against production settings |
| `make lock` | Rebuilds `uv.lock` and `requirements.txt` after a dependency change |
| `make db` | Starts the database on its own |

`make run` only starts the server. It does not install anything or run
migrations. If Django says migrations are pending, run
`uv run python sites_cms/manage.py migrate`.

Any other Django command: `uv run python sites_cms/manage.py <command>`.

## Apps

The Django apps live in `sites_cms/`.

| App | Holds |
|---|---|
| `accounts` | The user model |
| `assets` | The image and document models |
| `blog` | Blog index and post pages, categories, groups, tags and authors, the "Blog posts" admin listing |
| `blog_api` | Read-only blog endpoints for the websites, at `/api/v3/blog/` |
| `core` | Health check, logging, middleware, local commands |

The blog index is not created by a migration. `make seed` creates it, through
`blog.models.get_blog_index()`, and so will the WordPress importer.

## The blog API

Websites read posts from `/api/v3/blog/`, a router that `blog_api` adds to
Wagtail's v3 API (a preview in Wagtail 8.1; see
[decision 0005](decisions/0005-read-content-through-wagtail-v3-api.md)).
It only answers `GET`, needs no token, and shows only live, public posts,
whoever asks. Browse it at http://localhost:8000/api/v3/docs/. The
OpenAPI document is `/api/v3/openapi.json`. How it behaves, and why, is in
`openspec/changes/blog-delivery-api/` (later `openspec/specs/`).

| Endpoint | Returns |
|---|---|
| `posts/` | Post summaries, newest first. `limit` (at most 20) and `offset`; `include=body` adds `body_html` |
| `posts/<slug>/` | One post with `body_html`, `seo_title` and `search_description` |
| `posts/<slug>/related/` | Posts sharing the most tags with it. `limit` from 1 to 10, default 4 |
| `sitemap/` | Every matching post's `slug` and `updated_at`, unpaginated |
| `categories/<slug>/`, `groups/<slug>/`, `tags/<slug>/` | One term. A group also has its `parent` slug |
| `authors/<slug>/` | One author. Never their email or account |

The four post endpoints accept the scope filters (`category`, `tag`, `group`,
`tag_exclude`). `posts/` also accepts the listing filters. A repeated filter
matches any of its values, and different filters must all match:

| Filter | Endpoints | Matches |
|---|---|---|
| `category`, `tag`, `group` | all post endpoints | Posts with any of these slugs |
| `tag_exclude` | all post endpoints | Posts with none of these tag slugs |
| `author` | `posts/` | The author's slug |
| `featured` | `posts/` | `true` or `false` |
| `exclude` | `posts/` | Not these post IDs |
| `after`, `before` | `posts/` | Publish date (UTC) on or after, and before, a date such as `2026-11-01` |

Pass a site's scope filters on every post call (`posts/`, `posts/<slug>/`,
`posts/<slug>/related/` and `sitemap/`): a single post outside the scope is
not found, and omitting the scope on `related/` returns posts from other
sites. See [the blog API consumer guide](blog-api-consumers.md) for each
site's scope slugs and migration steps. A slug that does not exist matches
nothing, and excluding it has no effect. A parameter the endpoint does not
know, or a value of the wrong type, gets a `422`. Every error is an
`application/problem+json` document.

```bash
curl 'http://localhost:8000/api/v3/blog/posts/?category=ubuntu-tech-blog&tag_exclude=desktop&limit=2'
curl 'http://localhost:8000/api/v3/blog/posts/getting-started-with-kubeflow/?category=articles'
curl 'http://localhost:8000/api/v3/blog/sitemap/?group=ai'
curl 'http://localhost:8000/api/v3/blog/groups/kubeflow/'
```

Image and file URLs are absolute: from the storage backend when it gives
absolute URLs, otherwise from the request's host. Images are the original
files with their size; websites resize them. Reads never write: the
resized images in a body are made when the post is published, and a
missing one falls back to the original. Embeds are never fetched by the
API, and one not yet stored is shown as a link.

### Caching

Successful responses have `Cache-Control: public, max-age=60` and an
`ETag`; a request with a matching `If-None-Match` gets `304 Not Modified`.
The time is the `BLOG_API_CACHE_SECONDS` setting in `settings/base.py`.
Nothing is purged on publish.

### The contract check

`blog_api/tests/openapi-blog.json` is a copy of the blog paths, and the
schemas they use, from the OpenAPI document. `test_contract.py` fails on
any difference, naming each field, so a Wagtail upgrade cannot change a
response unnoticed. After a deliberate change to the API, update the copy
and review its diff with the pull request:

```bash
UPDATE_OPENAPI_CONTRACT=1 uv run pytest sites_cms/blog_api -k contract
```

## The WordPress migration tool

`tools/wordpress_migration/` moves the WordPress blog into the CMS. It is
an operator tool, not part of the CMS: nothing in `sites_cms/` imports it,
it has no Django app, settings, migrations or admin screens, and the CMS
starts and migrates without it. How it behaves, and why, is in
`openspec/changes/wordpress-blog-import/` (later `openspec/specs/`). The
production procedure is the
[WordPress blog migration runbook](runbooks/wordpress-blog-migration.md).

It has three subcommands. Run them from the repository root:

| Command | What it does | Needs |
|---|---|---|
| `fetch` | Downloads posts, terms, users, media metadata and the files posts use into a new snapshot folder. `--sample` (about 500 posts covering every kind; rehearsal only, leave it off for the real run), `--ids-file`, `--since DATE` or `--since last` limit the posts; terms are always fetched in full | WordPress credentials. No database |
| `load` | Loads a snapshot into the CMS. `--dry-run` writes nothing; `--force` applies the newest WordPress version over CMS edits; `--report FILE` writes JSON | The CMS database and media storage. No WordPress |
| `verify` | Checks the CMS against a snapshot and the legacy IDs websites use. Exits 1 on blockers. `--against-wordpress`, `--export-dir`, `--mapping-out` are for the final run | The CMS database. WordPress only for `--against-wordpress` |

`python -m tools.wordpress_migration <command> --help` lists every option.

`load` and `verify` start Django, so the CMS package goes on `PYTHONPATH`
and `DJANGO_SETTINGS_MODULE` names the target's settings. Run the tool from
the **same code revision and `uv.lock`** as the CMS it writes to, because it
writes through the CMS models:

```bash
PYTHONPATH=sites_cms DJANGO_SETTINGS_MODULE=sites_cms.settings.production \
  uv run --group wordpress-migration python -m tools.wordpress_migration load
```

Its dependencies are in the `wordpress-migration` dependency group, which
is not installed by default and is not in `requirements.txt`. `uv run
--group wordpress-migration` installs it; the Make targets below do that.

### Local Make targets

| Command | What it does |
|---|---|
| `make wp-fetch ARGS="--sample"` | `fetch`, with any options in `ARGS` |
| `make wp-load ARGS="--dry-run"` | `load` of the newest snapshot, report in `.wordpress-snapshot/load-report.json` |
| `make wp-verify` | `verify` of the newest snapshot, report in `.wordpress-snapshot/verify-report.json` |
| `make wp-sample` | Fetch the sample, load it, verify it |

### WordPress credentials

Only `fetch` and `verify --against-wordpress` read them, from the
environment or from `.wordpress-migration.env` (`--env-file` names another
file). Copy `tools/wordpress_migration/job.env.example` to
`.wordpress-migration.env` and fill it in:

| Variable | Meaning |
|---|---|
| `WORDPRESS_API_URL` | Optional. Default `https://admin.insights.ubuntu.com/wp-json/wp/v2` |
| `WORDPRESS_USERNAME` | The WordPress account |
| `WORDPRESS_APPLICATION_PASSWORD` | An application password for it. Write it unquoted; WordPress accepts it with or without its spaces |

Keep them out of `.env`: the Makefile exports `.env` to every command, and
the CMS never needs them. They are not Django settings.

### Snapshots and exports are private

A snapshot holds drafts, private posts and authors' emails. Snapshots go
in `.wordpress-snapshot/`, local exports in `.wordpress-export/`, and
credentials in `.wordpress-migration.env`; all three are git-ignored.
Delete local snapshots when you are done. The final operator export and
consumer mapping are kept elsewhere, as the runbook describes, never in
the repository or the scratch folder.

### Rehearse locally

```bash
make wp-sample
```

The first run fetches the sample from WordPress (slow), then loads and
verifies it. To change the importer and try again without fetching, start
from an empty database and load the same snapshot:

```bash
docker compose down -v      # deletes the local database
make db
uv run python sites_cms/manage.py migrate
uv run python sites_cms/manage.py create_local_admin
make wp-load
make wp-verify
```

Skip `make seed` for a rehearsal: its sample terms are matched by slug,
which is a useful test but not a clean one. A second `make wp-load` should
report no created or updated objects.

The load report's `html_reasons` counts why nodes became HTML blocks. Use
it to tune `HARMLESS_CLASSES` and `HARMLESS_STYLES` in `convert.py`.

The tool's tests are in `tools/wordpress_migration/tests/` and run with
`make test`. They use a fake WordPress and never touch the network.

## Versions

| | Version | Notes |
|---|---|---|
| Python | 3.12 | Set in `.python-version` |
| Django | 5.2 | Long-term support release, supported until April 2028 |
| Wagtail | 8.1 | Then 8.2, then 8.3 (long-term support, May 2027) |
| PostgreSQL | 16 | The only database, including for tests |

### A warning about Wagtail documentation

Search results often land on docs for an old Wagtail version, and many
tutorials are older still. Settings and import paths have changed over the
years. Before following a page:

- Check the version in the page address. Use
  `https://docs.wagtail.org/en/v8.1/...` or `/en/stable/`.
- When in doubt, read the installed code in `.venv/lib/python3.12/site-packages/wagtail/`.
  It is always right.
- Our tests fail if our own code uses something Django or Wagtail has
  deprecated, so `make test` will catch most out-of-date advice.

The settings in this project were checked against the project template that
Wagtail 8.1 itself generates (`wagtail start`), on 23 November 2026.

## Settings

Settings live in `sites_cms/sites_cms/settings/`.

| File | Used for | What differs |
|---|---|---|
| `base.py` | Shared by all | Apps, middleware, Wagtail options |
| `dev.py` | `make run` | Debug on, email printed in the terminal, any host allowed |
| `test.py` | `make test`, CI | Debug off, fast password hashing, email kept in memory, uploads in a temporary folder |
| `production.py` | Staging and production | Everything from environment variables |

Staging and production use the same file. They differ only by environment.

### Environment variables

Locally you need none. To override one, copy `.env.example` to `.env`.

| Variable | Where | Meaning |
|---|---|---|
| `DATABASE_URL` | Local, CI | PostgreSQL address. Default `postgresql://sites_cms:sites_cms@localhost:5434/sites_cms` |
| `DB_PORT` | Local | Port the database container uses on your machine. Default 5434, chosen to stay clear of a PostgreSQL you may already run on 5432 |
| `DJANGO_SECRET_KEY` | Production, required | Signing key |
| `DJANGO_ALLOWED_HOSTS` | Production, required | Host names, as a JSON list or separated by commas |
| `DJANGO_BASE_URL` | Production, required | Public address of the CMS, with `https://` |
| `POSTGRESQL_DB_CONNECT_STRING` | Production | Database address from the PostgreSQL charm. `DATABASE_URL` is used if this is unset |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | Production, optional | Mail server. Without `SMTP_HOST`, emails are logged and dropped |
| `EMAIL_FROM` | Production, optional | Sender address |
| `SENTRY_DSN` | Production, optional | Turns on error reporting |
| `COMMIT_ID` | Production, optional | Shown by the health check |

Production refuses to start if a required variable is missing, and the
error names the variable.

New variables are read through the helpers in `sites_cms/sites_cms/env.py`
(`env_str`, `env_bool`, `env_list`), and added to this table and to
`.env.example`.

## How to

### Add a dependency

1. Add it to `dependencies` in `pyproject.toml` (or the `dev` group for a
   tool only developers need).
2. Run `make lock`.
3. Commit `pyproject.toml`, `uv.lock` and `requirements.txt` together.

`requirements.txt` is generated for the production image. Never edit it or
`uv.lock` by hand. CI fails if either is out of date.

### Add an app

```bash
cd sites_cms
uv run python manage.py startapp blog
```

Then add `"blog"` to `INSTALLED_APPS` in `settings/base.py`, delete the
generated `tests.py`, and create a `tests/` folder with an `__init__.py`.

### Change a model

```bash
uv run python sites_cms/manage.py makemigrations
uv run python sites_cms/manage.py migrate
```

Commit the migration with the model change. `make check-migrations` and CI
fail if you forget.

### Run one test

```bash
uv run pytest sites_cms/core/tests/test_views.py -q
uv run pytest -k "status_check" -q
```

`make test` keeps the test database between runs to stay fast. After
switching branches with different migrations, run
`uv run pytest --create-db` once.

### Build the production image

The production image is a rock, built by `rockcraft.yaml` at the
repository root with the `django-framework` extension. You need the
`rockcraft` snap and LXD.

```bash
rockcraft pack                # writes sites-cms_<version>_amd64.rock
rockcraft.skopeo --insecure-policy copy \
  oci-archive:sites-cms_0.1.0_amd64.rock docker-daemon:sites-cms:0.1.0
```

In the image:

- Gunicorn serves the app on port 8000 with the production settings.
- The application code is in `/django/app`.
- Static files are collected at build time into `/django/static-collected`
  and served by WhiteNoise.
- `DJANGO_SETTINGS_MODULE` defaults to the production settings, so
  `python3 manage.py migrate` in the container needs only the production
  environment variables.

Run it with the production variables from the table above, for example
`docker run -p 8000:8000 -e DJANGO_SECRET_KEY=... sites-cms:0.1.0`.
`rockcraft clean` removes the build container.

### Build and try the charm

The charm is in `charm/`. It uses the `django-framework` extension of
Charmcraft and runs the rock above. You need the `charmcraft` snap, and Juju
with a Kubernetes cloud (MicroK8s with the `registry` add-on works) to try
it.

Run these from the repository root:

```bash
(cd charm && charmcraft pack) # writes charm/sites-cms_amd64.charm
```

`charmcraft pack` downloads the charm libraries into `charm/lib/`. They are
not committed.

To try it, push the rock to the MicroK8s registry and deploy:

```bash
rockcraft.skopeo --insecure-policy copy --dest-tls-verify=false \
  oci-archive:sites-cms_0.1.0_amd64.rock \
  docker://localhost:32000/sites-cms:0.1.0
juju add-model sites-cms
juju deploy postgresql-k8s --channel 16/stable --trust
juju deploy ./charm/sites-cms_amd64.charm \
  --resource django-app-image=localhost:32000/sites-cms:0.1.0
juju integrate sites-cms postgresql-k8s
juju run sites-cms/0 create-superuser username=admin email=admin@example.com
```

The charm stays blocked until PostgreSQL is integrated. It sets
`DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_BASE_URL` and
`POSTGRESQL_DB_CONNECT_STRING`, and runs `manage.py migrate` on start. Add
host names with `juju config sites-cms django-allowed-hosts=<host>`. Admin
login needs HTTPS, so sign in through an ingress with TLS. The charm creates
no default admin: `create-superuser` returns a random password. See
[the admin accounts runbook](runbooks/admin-accounts.md) for changing
passwords.
`juju destroy-model sites-cms --destroy-storage` removes it all.

### Test the charm

The charm adds no code to paas-charm, so its tests cover only what joins
it to this project. Run them from `charm/` with `uvx tox`. Both need
`charmcraft fetch-libs` first.

- **Unit** (`uvx tox -e unit`, seconds): checks that PostgreSQL is the only
  required integration, and loads the production settings with the
  environment the charm generates. A renamed or new required setting fails
  here. Needs the `charmcraft` and `uv` commands.
- **Integration** (about 4 minutes): deploys the packed charm and the rock
  into a temporary model, with PostgreSQL. Checks blocked and active
  status, the health check, both actions, `django-allowed-hosts` and
  removing the database. Push the rock as above, then:

```bash
uvx tox -e integration -- --controller microk8s-controller \
  --charm-file ./sites-cms_amd64.charm \
  --rock-image localhost:32000/sites-cms:0.1.0
```

Always pass `--controller`. Without it the model is added to whichever
controller is current. `--keep-models` keeps the model for debugging.

## What CI checks

Every pull request runs five jobs: `lint`, `test`, `migrations`, `lockfile`
and `audit` (known vulnerabilities in dependencies). All must pass.

Every push to `main` also deploys, to staging and then production on each
cloud in `.github/deploy-targets.json`. See
[the deploy runbook](runbooks/deploy.md).

## How fast it is

Measured on 23 November 2026.

| Moment | Target | macOS (Apple silicon) | Linux |
|---|---|---|---|
| `make run`, database already up, to the login page | under 5 s | 2.0 s | not measured yet |
| Save a file, to the server answering again | under 3 s | not measured yet | not measured yet |
| `make setup` on a fresh clone, images already pulled | under 1 min | not measured yet | not measured yet |
| `make test`, test database already created | under 15 s | 2.7 s | not measured yet |
| `make test`, creating the test database | under 15 s | 8.4 s | not measured yet |

Please fill in the gaps when you first set the project up.

## Troubleshooting

**"connection refused" on port 5434.** The database is not running. Run
`make db`.

**Port 5434 is already in use.** Put `DB_PORT=5435` and a matching
`DATABASE_URL` in `.env`.

**Tests fail with a missing table or column.** The kept test database is
out of date. Run `uv run pytest --create-db`.

**Start again from nothing.** `docker compose down -v` deletes the local
database. Then `make setup`.
