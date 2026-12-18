# Zero Trust Automation

Zero Trust Automation is Bifrost's name for the security model that governs
roles, organization reach, run identities, and workflow permissions.
Authenticated automation checks platform operations against the run user's
current authority.

## Roles, Reach, and Identity

Roles grant named permissions. Their organization or platform boundaries
determine the run user's reach. Workflow permissions can add powers only within
that reach.

A run records its original user and acting identity separately. Run As changes
who performs an action and receives its attribution. The original run user's
current roles and reach continue to decide whether the action is allowed.
Unattended runs require an identity selected for the workflow, Agent, or Service.

## Workflow Access Modes

The Workflow Access panel shows the effective mode:

| Mode | Permissions added to the run user's own roles |
| --- | --- |
| **Full Access** | Every named permission, including Secrets, within the run user's organization reach. |
| **Declared Permissions** | Only the workflow's configured permissions, within the same reach. |

Table and file policies still apply. Role conditions use the original run
user's own role membership. Agents and inline scripts add no workflow powers.
Solution outbound-access settings separately control network access.

Full Access remains the platform default. This upgrade does not convert
workflows to Declared Permissions.

## Allow Table Writes Only Through Workflows

Use this complete table policy to let reviewers read rows directly and
require a workflow to record decisions. Rules grant access independently.
Remove other write grants, including Admin Bypass, to require a workflow
even for administrators.

```yaml
policies:
  - name: reviewers_read
    actions: [read]
    when: {call: has_role, args: ["Review Approver"]}
  - name: workflow_writes
    actions: [create, update]
    when: {authority: workflow}
```

The server verifies the running workflow in both permission modes. Direct
app and API calls, inline scripts, agents, and services lack this authority.
The workflow still runs within the original user's organization reach.
For a Solution table, turn off **Allow Inbound Access** to restrict writes
to that installation's workflows. With inbound access on, workflows from
outside the installation can also match this rule. Check who can approve
each review in the workflow, or combine the authority with a role using `and`.

## Solution Permission Requests

A Solution declares each workflow's requested mode and permission capabilities.
An administrator reviews and approves the request for that installation. Changed
requests require approval again. New explicit requests start with no added
capabilities until approved. Declared Permissions requests cannot inherit Full
Access from the platform default. Runtime approval is bound to the current
installation and request digest; revoked or stale approvals add no capabilities.
Removing a request keeps its existing restriction. Existing Full Access installs
retain their mode until explicitly restricted.

Open **View Settings** from a managed workflow's actions, then select **Access**
to see its Solution request and approval status. Managed settings remain read-only.
A Platform Admin can select **Review Permission Request** to review a pending
declaration, including a workflow already using Declared Permissions. Applying
that review approves the exact mode and permissions declared by the installed
Solution. Analyzer suggestions are shown separately and do not replace the
declaration. An unchanged declaration keeps its approval on the next deploy;
changing its mode or permissions requires approval again.

The API and manifest values remain `full` and `restricted`; `restricted` is the
stored value for Declared Permissions. For example, a Solution workflow can
request:

```yaml
requested_permissions:
  mode: restricted
  grants:
    - permission: tables.read
```

These permission capabilities add no organizations to the run user's reach.

## Moving to Declared Permissions

Use workflow operation usage and code dependencies to identify the permissions
and organization boundaries a workflow needs. Access Checks records refusals
and selected policy and secret decisions, but it omits successful named
permission checks. It is evidence, not a complete usage analysis.

Approve a narrower Solution permission request, then verify the workflow's
expected paths before converting the next group. Keep Full Access where its
broader permissions are still required.
