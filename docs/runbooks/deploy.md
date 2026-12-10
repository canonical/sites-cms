# Deploy to staging and production

How the CMS gets to its clouds, and how to add a cloud. The workflows are
in `.github/workflows/`, and the list of clouds is in
`.github/deploy-targets.json`.

## What happens on a deploy

Every push to `main` packs the rock and the charm once, then deploys to
every cloud in `deploy-targets.json` at the same time. Within each cloud:

1. **Check.** The cloud's GitHub environment must have all its variables
   and secrets (below). If it has none, the cloud is skipped with a
   warning on the run. If it has only some, the cloud fails and the
   message names what is missing.
2. **Staging.** The charm is refreshed in the staging model, and the job
   waits until every unit runs the new revision and is active and idle.
3. **Production.** The same, in the production model. It runs only if
   staging succeeded.

A failure in one cloud does not stop the others. The image is deployed by
digest, so each cloud runs exactly the image that was packed.

A deploy recreates the pods, which deletes the WordPress migration's
working files on `sites-cms/0`. Pause merges to `main` while a migration
runs; see the [migration runbook](wordpress-blog-migration.md).

## Deploy by hand

Actions, then Deploy, then Run workflow:

- **Branch** and optional **commit**: what to deploy.
- **Environment**: `staging` deploys staging only. `production` deploys
  staging, then production.
- **Clouds**: `all`, or a comma-separated list such as `ps7,ps6`.

To roll back, run it with the commit of the last good deploy. Its image
is already in GHCR, so only the charm is packed again.

## Add a cloud

1. Add it to `.github/deploy-targets.json`. `environments` must include
   `staging`; add `production` once that model exists. `runner` is the
   self-hosted runner label (or list of labels) that can reach the
   cloud's Vault and Juju controller.

   ```json
   "ps7": {
     "environments": ["staging", "production"],
     "runner": ["self-hosted", "self-hosted-linux-amd64-jammy-private-endpoint-medium"]
   }
   ```

2. In the repository settings, create a GitHub environment with the same
   name as the cloud (Settings, then Environments). Staging and production
   share it, because they share the controller and Vault; only the model
   differs. Add:

   | Kind | Name | Example (PS7) |
   |---|---|---|
   | Variable | `JUJU_CONTROLLER_NAME` | `jaas-ps7` |
   | Variable | `JUJU_CONTROLLER_ADDRESS` | `jaas.ps7.canonical.com:443/k8s-jaas-ps7-jimm-jimm` |
   | Variable | `VAULT_ADDR` | `https://vault.ps7.admin.canonical.com` |
   | Variable | `JUJU_MODEL_STAGING` | the staging model's short name |
   | Variable | `JUJU_MODEL_PRODUCTION` | the production model's short name, if the cloud has production |
   | Variable (optional) | `JUJU_APP_NAME` | defaults to `sites-cms` |
   | Secret | `VAULT_APPROLE_ROLE_ID` | Vault AppRole role ID |
   | Secret | `VAULT_APPROLE_SECRET_ID` | Vault AppRole secret ID |
   | Secret | `VAULT_CREDENTIALS_PATH` | path of the JAAS service account in the `secret` KV mount, without the mount or `/data/` |

   Put them on the environment, not the repository: the values differ
   per cloud, and the check counts a cloud with an empty environment as
   not set up.

A cloud listed in the file but with an empty environment is skipped, so
the file can be changed before the environment is ready.
