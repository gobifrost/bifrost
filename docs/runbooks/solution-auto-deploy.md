# Automatic Solution Deployments

In **Solutions**, install from a repository or edit the Git settings of an
existing Solution. Select the connection, repository and subfolder, then
choose **Deploy From**.

| Source | What a deployment checks out |
| --- | --- |
| Branch | The selected branch, or the repository default when left unspecified. A new commit can deploy without a version bump. |
| Latest Stable Release | The tag of the release GitHub designates as latest. Bifrost rejects drafts and prereleases. If no stable release exists, the install or update stops. |
| Specific Release or Tag | A named ref for manual updates. Protect release tags on GitHub to prevent them moving. |

GitHub releases apply to the whole repository. A subfolder selects which
Solution to install from the checkout. Use separate repositories for independent
release streams. The version shown on the Solution comes from
`bifrost.solution.yaml` and can differ from the GitHub tag.

Turn on **Automatic Deployments** to follow a branch or the latest stable
release. You can check every 15 minutes, hourly, every six hours, or daily.
A GitHub App with webhooks also supports immediate updates on a push or
stable release, with a six-hour check for missed events. Scheduled checks
can use a public repository, a scoped personal token, or a GitHub App.
Bifrost checks the current permissions of the person who enabled updates.
If that person lacks permission for a change in the package, the deployment
is blocked. Review the deployment result in notifications.

## Upgrade Existing Installs

Upgrade the API, workers and scheduler together before enabling automation.
Existing installs keep their saved reference and manual deployment behavior.
To opt in, explicitly choose Branch or Latest Stable Release in the editor,
confirm the repository and subfolder, then enable automatic deployments.
Turning the switch off preserves the selected source for manual updates.

New GitHub Apps request push and release events. For a previously registered
App, open **Settings → GitHub → Connections** and choose **Set Up Webhook**
from the saved connection’s actions menu. In the App registration on GitHub, activate the webhook,
use the displayed HTTPS callback URL and the same signing secret, then
subscribe to Push and Release. GitHub must be able to reach the callback.
Use a schedule if inbound requests are unavailable. No GitHub Actions
workflow or public App registration is required.

For a private repository with a token, use **Add Connection** and the personal
token toggle. Grant read-only Contents access to the selected repository.
Workspace credentials remain separate. A public repository needs no connection
but still shares GitHub's unauthenticated API limits.

## CLI

```bash
bifrost git connections setup --source solution --personal-token --org Acme
bifrost solution install-repo https://github.com/acme/catalog --org Acme \
  --connection Catalog --latest-release --auto-deploy hourly
bifrost solution git connect <install-id> https://github.com/acme/catalog \
  --connection Engineering --branch main --auto-deploy webhook
```

Use `--ref v1.2.0` for a specific release tag. Select `--auto-deploy off`
with the same branch or release settings to resume manual updates.

## Optional GitHub Actions Workflow

Use this alternative when GitHub environment approvals should control deployment.
Keep native automatic deployments off for that install.

1. In Solutions, connect the target install to the repository, its subfolder if
   needed, and the `production` branch. Verify one manual update first.
2. Create a dedicated non-human Bifrost identity with access to list the
   intended install, deploy it and read its job status. Configure
   [GitHub Actions workload federation](workload-identity-federation.md) for
   the exact repository, workflow, production environment and branch. Use
   the Bifrost API URL without a trailing slash as audience. Allow enough
   token lifetime for the job to finish.
3. Protect the GitHub production environment and branch. Set environment
   variables `BIFROST_API_URL` and `BIFROST_SOLUTION_ID` (the install UUID).
   Copy [the example](../../examples/solution-auto-deploy.yml) into
   `.github/workflows/deploy-solution.yml` in the Solution repository.
   Adjust the branch in both places together. For a monorepo use a distinct
   concurrency group per install and include all shared dependencies in any
   path filter.
4. Merge a reviewed change. Check the Actions run and Bifrost job notification.
   Revert on the protected branch to roll back code. Data migrations need their
   own recovery plan.

The workflow requests a short-lived identity token and waits for the existing
Solution Git sync job. Bifrost fetches the **configured branch head at job time**,
which can include subsequent merges. GitHub does not send the repository
contents to Bifrost. A release event alone would still pull that configured
ref. Avoid pointing production at `main` and assuming a release event pins it.

The six-hour update check remains independent. It compares the version in
`bifrost.solution.yaml` for the selected subfolder and emits
`solution.update_available` when an update first appears. It does not trigger
this workflow. A push sync can apply changes without a version bump.

## Table Changes

A Solution update reconciles table declarations by ID. Keep each table's ID
stable across releases. Removing a populated table, or removing a declared
column whose key still exists in a document, stops deployment before any
entities change. This applies to both manual deployments and Git sync.
Empty tables and unused column declarations can be removed. Changing a type
hint leaves existing document values untouched.

For a rename, ship the new column first. Migrate and verify the existing
values, update readers and writers, then remove the old key from documents
before retiring its declaration. The deployment preview lists removed tables.
The populated-column check runs during deployment.
