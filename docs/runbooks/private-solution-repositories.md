# Private Solution repositories

Install from a public GitHub repository directly from **Solutions**. For a
private repository, give Solutions in the target Bifrost scope read access
through a GitHub App or a dedicated, repository-scoped personal token.

1. Open **Settings → GitHub → Connections**. The list shows each connection
   with the organization that can use it. Global connections are for global
   installs only. Managing connections requires both GitHub settings and
   Solution management permissions.
2. Choose **Add Connection** and set **Available To**, or choose **Manage
   Repositories** on an existing App to keep its current scope.
   Authorize in GitHub, select the installation and repository, then save
   the connection with a recognizable name. Enable **Allow Workspace Sync**
   only when this connection also needs write access. Existing workspace
   credentials stay private until you explicitly grant a Solution access.
3. In **Solutions**, install from a repository. Choose the destination,
   connection, repository and optional subfolder. Follow a branch or the latest
   stable release, or select a specific tag. Review
   the preview before installing. GitHub releases resolve to their tag names.
   See [automatic deployment](solution-auto-deploy.md) for an opt-in example.

The CLI accepts a saved name or ID. Use the ID if names collide.

```bash
bifrost git connections setup --source solution --org Acme
bifrost solution git sources --org Acme
bifrost solution git refs https://github.com/acme/solutions --connection Catalog --org Acme
bifrost solution install-repo https://github.com/acme/solutions \
  --connection Catalog --org Acme --subpath packages/example --ref v1.2.0
bifrost solution git connect <install-id> https://github.com/acme/solutions \
  --connection Catalog --subpath packages/example --branch production
bifrost solution sync <install-id>
bifrost solution import-workspace --repo https://github.com/acme/solutions \
  --git-source-id <source-uuid> --org Acme --path packages/example --preview
```

Use `--global` to select Global explicitly; omitted scope on source listing and
installation means the caller's home organization. Workspace snapshot imports
retain their existing Global default. Reconnection uses the install's scope.
REST callers pass `git_source_id` with repository coordinates. Existing MCP
tools do not expose these Solution repository operations.

**Disconnect** disables future fetches and preserves installed bindings.
It does not revoke the GitHub installation or interrupt accepted, staged installs.
Reconnect explicitly after restoring access. Repository removal, installation
revocation/suspension, changed source generation and rate limits stop a private
fetch; they never select public or personal-token authentication. Changing scope
retains the selected binding until an operator chooses a valid source or Public
Repository explicitly.

Solution tokens, App keys and client secrets are encrypted in instance configuration. They are
absent from normal responses, Git remotes, job payloads and portable Solution
packages. A package moved to another instance requires an explicitly configured
source there. Public repositories and ZIP packages retain their existing paths.

Upgrade all APIs, schedulers and executors before enabling private sources and
drain old executors first. New Git sync and update-check jobs use payload version
2; current runners can finish version 1 jobs. An old scheduler's version 1 sweep
cannot enforce private-source authentication, so mixed-version use is unsupported.
No live App registration, installation, permission change or production rollout
is performed by the source contribution's tests.
