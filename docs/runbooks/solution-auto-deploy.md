# Deploy a Solution from a protected branch

Use a branch such as `production` for a rolling release. Keep unfinished work on
`main`. Promote reviewed changes by merging them into `production`. Choose a
published release or tag instead when the install must stay on one version.
A release selects its Git tag. Tags can move, so protect release tags on GitHub.
A pinned install does not follow later releases.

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
