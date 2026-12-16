# Personal Connections

Part of the agent workspace update. These are proposed PR boundaries. The design uses existing Integration and MCP configuration, Solution declarations and OAuth handling. Keep one user-facing update across the PRs.

A publisher ships a scheduling App. An admin imports it, sees where the tenant ID comes from and configures OAuth once. Each person connects their own calendar when opening the App. Someone who already connected in Chat goes straight to the calendar. Nobody re-enters a tenant ID that the organization already maintains.

## What travels with a Solution

Use the existing `.bifrost/connections.yaml` declaration for portable connection requirements. App and tool declarations refer to the relevant requirement within the install. A standalone App can reference an approved local template. Keep field definitions in one place.

| Package carries | Destination supplies |
| --- | --- |
| Connection name, kind, personal requirement and purpose | Approved local template, access policy and eligible users |
| Field key, display label, managed flag and optional source integration by portable name | Local source binding, organization mapping, explicit override or personal value |
| Integration OAuth URL templates, flow, audience and requested scopes for both kinds | Client credentials, local redirect URI, tokens, consent and grants |

For example, a server URL may contain `/tenants/{tenant_id}/`. The example below is a fragment of the declaration's `template`. Use the same field schema for an Integration and an MCP server.

```yaml
connection_fields:
  - key: tenant_id
    label: Tenant ID
    managed: true
    source_integration: Microsoft 365
  - key: workspace_id
    label: Workspace ID
    managed: false
```

The importer uses the destination organization's Microsoft 365 mapping for `tenant_id`. It reads only the entity ID. A local override wins and clearing it restores the mapped value. If neither exists, the admin must supply the managed field. The person connecting supplies an unresolved unmanaged field such as `workspace_id`. Use the same rules for OAuth and the server URL. Never infer a tenant from an email address or use another organization's default.

## Local review

The examples use the connection handlers in this branch. The qualification notes below distinguish browser and worker tests from live provider checks.

A workflow can request its caller’s account explicitly.

```python
from bifrost import integrations

calendar = await integrations.get("Calendar", personal=True)
```

A missing personal grant returns `needs_reauth` with a connection kind, connection ID and Bifrost URL. Chat and Apps can display a Connect action. An external MCP client gets an absolute URL. Reconnect first, then decide whether to repeat an interrupted operation. A workflow may already have made changes before it requested access.

An authorized administrator can inspect an MCP connection, replace its overrides and clear them using the SDK.

```python
from bifrost import connections

before = await connections.get_mcp(connection_id)
updated = await connections.update_mcp(connection_id, {"tenant_id": "north"})
cleared = await connections.update_mcp(connection_id, {})
```

The corresponding CLI commands accept a connection UUID. The update replaces the whole override dictionary.

```shell
bifrost connections get-mcp "$CONNECTION_ID" --json
bifrost connections update-mcp "$CONNECTION_ID" --connection-field-overrides '{"tenant_id":"north"}'
bifrost connections update-mcp "$CONNECTION_ID" --connection-field-overrides '{}'
```

### Personal Integration pilot

For a new Integration, enable **Allow Personal Connections**. For new authorization code connections, **Use Bifrost Client Identity** starts enabled. Enter the provider’s exact HTTPS issuer URL and run discovery. Turn the switch off to use a registered app. Discovery checks the issuer and its support for client ID metadata. The administrator supplies the scopes and, where required, the resource URL. Bifrost publishes an identity per Integration instance with one callback URL and uses PKCE. Existing client registrations stay in place.

This requires a stable, public HTTPS address. Changing the public origin or recreating the instance changes the client ID. Users must consent again. A temporary development URL is suitable only for short tests. Remove the test identity and permissions in the provider when finished.

For the Microsoft Graph pilot, retrieve `https://login.microsoftonline.com/{tenant_domain}/oauth21/2026-08/.well-known/openid-configuration` and use its exact `issuer` value. The tenant-specific preview endpoint advertised client ID metadata support in the pilot. The standard `v2.0` endpoint did not. Verify the provider's current metadata when configuring a new connection. Microsoft documents this client type as [a public preview](https://learn.microsoft.com/en-us/entra/agent-id/client-id-metadata-documents). In the profile test, the OAuth resource is `https://graph.microsoft.com` and the initial scope is `https://graph.microsoft.com/User.Read`. The refresh test adds `offline_access`, runs `await graph.oauth.refresh()`, and verifies the SDK can reload the persisted grant before calling Graph. The workflow checks the identity returned by `GET /v1.0/me?$select=userPrincipalName` and returns only the HTTP status and whether the account matched. It never reads mail.

A user who has no grant sees **Connect** in **User Settings → Connections**. An organization mapping may supply the tenant in the authorization and token endpoints. Credential refresh rechecks the mapping and destination. A changed destination requires a new sign-in. For shared service access, use a separate registered client.

### Who owns a personal connection

An administrator approves the template, configures OAuth and decides which tools agents may use. Each person signs in with their own account. A plain template needs no organization, integration mapping or shared account. For example, on a compatible Linear server with personal connections enabled, Bifrost supplies its client identity and people can connect directly. For a registered OAuth app, configure its client details once under **Personal Connections**.

A private MCP template has a single tool list. An administrator refreshes it with their own account and grants selected tools to agents. Calls still require the current person’s grant. An unattended agent cannot use it. An organization can configure its own MCP client when it needs a different destination or a shared account.

**My Connections** shows one card per MCP template. An organization client for the same destination inherits the template sign-in, even if its service account uses a different client ID. Links from Chat and Apps use the same sign-in. Tool approvals stay with the catalog the administrator assigned to the agent.

A different server URL or a tenant field supplied by a mapping or override requires separate consent. People with access to multiple destinations can switch between them on the same card. An existing organization grant stays on its original client until disconnected. New sign-ins then follow the current settings. An organization that turns off personal access on its connection does not inherit personal sign-in for that connection.

An Integration uses an organization-specific grant when a mapping or override supplies a connection field or a mapped entity ID appears in the OAuth request. An unrelated mapping does not require another sign-in. Existing organization grants keep their original scope. Enabling a template never moves a grant to a broader scope. Disconnect removes the local credential. Revoking consent at the provider is a separate step.

### Returning from sign-in

Chat, Apps and Settings keep the original view open while the provider signs the user in through a popup. The row confirms the saved status before the caller resumes. A popup message alone cannot resume an App. A link opened outside Bifrost goes to **User Settings → Connections**, where the matching Integration or MCP row receives focus. The link grants no additional access. Disconnect is available in Settings.

### Connecting other providers

Start with the provider’s current MCP endpoint. Discovery follows the resource’s advertised authorization server, including an issuer on another host. If conventional resource metadata URLs are unavailable, Bifrost checks for a Bearer challenge that names a metadata document for the same resource. The optional OAuth audience is separate from the MCP resource URL.

Choose only the permissions the connection needs. A vendor’s advertised list describes options. The personal sign-in screen shows the requested set. Changing the authorization or token endpoint clears the discovered issuer identity. A scope change keeps discovery and requires existing bound accounts to reconnect.

Both editors support a registered public client with PKCE and a registered confidential client using HTTP Basic or a form secret. A compatible issuer can use the public client document at the deployment’s HTTPS origin. Some issuers list only credential-bearing token authentication methods even when their URL clients work. Check client metadata support, the authorization code grant and S256, then qualify interactive sign-in. Dynamic registration remains outside this implementation.

For the Linear pilot, use `https://mcp.linear.app/mcp` with only `read` and a test workspace. Leave shared Chat and autonomous access off. After personal sign-in, refresh the catalog with the signed-in user. Listing tools does not invoke them. Newly discovered tools, restored tools and tools with a changed input schema require administrator review. Review the current inputs before enabling a tool and saving the connection.

### Review before rollout

- The migration keeps the shared identity for each existing organization connection with shared Chat enabled, a service credential and no personal credentials. Connections with personal grants continue to require the caller’s own account. Service access for autonomous work is independent.
- A Solution carries declared permission scopes and field definitions. Import compares the requested and local sets, including permissions only the destination requests. An older declaration without a scope list leaves that comparison unspecified. The administrator supplies the destination MCP endpoint and client. Keep credentials, tenant choices and user grants local.
- Deleting a Bifrost grant forgets the saved credentials. Provider-side consent may require separate removal. The Microsoft 365 Mail pilot was blocked before consent. Graph profile access does not qualify Mail.

### Local qualification through `f5cefa7f2`

- **Solutions and Apps.** The browser test installed the same package in two organizations. An ordinary user connected the directory and calendar. The managed tenant stayed out of the user prompt. Upgrading preserved these grants. A second user in the other organization still needed both accounts. Disconnecting one account blocked only the App that required it.
- **Chat.** A worker executed a bound workflow tool for a signed-in user with the user's personal grant and retained the agent origin. A browser test supplied a failed tool receipt, confirmed the reconnect action was visible outside collapsed activity and checked that signing in and reloading kept the conversation without resubmitting the turn.
- **External MCP.** The MCP SDK client exercised URL elicitation and link-only recovery. The agent-scoped tool wrapper uses the same error handling. Verify the intended desktop client separately if its exact prompt behavior matters.
- **Schedules.** The worker reloaded the initiating user for a delayed human workflow. A system schedule could not use that user's grant. An unattended agent has no interactive tool authorization.
- **Providers.** Linear accepted one read-only self-profile tool call. The tool remained disabled after the check. Microsoft Graph accepted a refreshed personal credential and returned the expected profile. Removing the local credential made the next call request sign-in. No Mail permission was requested.

The two-organization test used fixture providers. The live calls ran separately on the development stack. No third-party desktop client, external ticket creation or production tenant was part of this run.

## Delivery order

### PR 1. Define and package connection fields

Add the field schema to both template types, the shared resolver, SDK and CLI. Support listing effective sources, setting an override and clearing it. Keep permission to inspect personal values separate from template administration. Reject duplicate field keys and undeclared substitutions in new templates. Preserve existing `{entity_id}` behavior for older packages.

Include the portable representation in this first change. Extend the existing Solution definition reader, capture, export, import and installed declaration storage together. Preserve the connection kind when an integration and an MCP server share a name. Capture explicit dependencies even when a workflow source scan finds nothing. Keep Git sync's environment-specific MCP connections and agent grants out of portable packages. Audit OAuth defaults and redirect URLs for source-specific values.

**Proof.** Export, install in a second organization, re-export and compare the declaration. Exercise a fresh capture and an already installed Solution. Test two organizations, one override, clearing it and a missing mapping. Inspect the archive for seeded private values, provider IDs, client credentials, tokens and source organization IDs. Existing packages still load.

### PR 2. Share configuration and branding

Reuse the field editor, OAuth settings, source and override controls and logo handling in both admin editors. Keep MCP discovery in its existing editor. Show a preview for a selected organization with each value's source. Prefer the server's advertised icon when available. Validate the image, use the existing thumbnail pipeline and offer an upload. Keep an uploaded logo across rediscovery. Missing artwork never blocks setup.

**Proof.** The UI, SDK and CLI agree on resolution before and after clearing an override. Test a usable, missing and invalid server icon and a deliberate upload. No credentials appear in previews.

### PR 3. Show requirements during import and upgrade

Use one field comparison for ZIP install, CLI deploy, Git-backed deployment and workspace bundle import. Preview is read-only. Show the connection, affected App, requested permissions, destination match and each field's source. Separate administrator work from what each user will do later.

| Preview result | Action |
| --- | --- |
| Tenant ID supplied by Microsoft 365 | Show the local mapping source. Allow an organization override. |
| Tenant ID missing or its source cannot be resolved | Offer a permitted local source or override. Mark the affected connection as needing admin setup. |
| Workspace ID supplied by each user | Defer entry until that person connects. |
| Existing template lacks a required field or has conflicting settings | Show the differences and link to the shared editor. Recheck after the admin resolves them. |
| No local template | Offer setup from the portable definition. Require admin approval before making it available to users. |

Preserve the existing rule that imports never overwrite configured integrations. Apply it to MCP as well. Keep declarations separate from live settings. Recheck at apply time. A name match alone cannot establish readiness. Never grant tools, activate personal access or change an existing credential through import. Removing a requirement leaves shared templates and other installs intact.

**Proof.** Install v1 with a configured local connection. Upgrade to v2 adding a managed field and an unmanaged field. Preview identifies both. The admin resolves only the managed one. Cancel, repeat and re-import without duplicate records or changes to existing credentials, grants, mappings or overrides. Verify both the setup checklist and headless output. Preserve legacy OAuth warnings for existing declarations.

### PR 4. Connect and revoke personal accounts

Enable **Allow Personal Connections** on admin-approved templates and expose eligible choices in **User Settings → Connections**. Use the same resolved fields for authorization, exchange, refresh and invocation. Constrain substitutions to approved destinations. Bind authorization to the user, destination and any organization supplying the configuration. Reconnect when a change redirects the account to another tenant or provider. Keep personal credentials isolated from service credentials.

**Proof.** Connect two users in one organization and the same provider in a second organization. Exercise cancellation, refresh, permission loss, changed destination and disconnect. An authorized personal schedule rechecks access at execution. A system trigger cannot borrow a user's credentials. A missing personal grant cannot select a service account.

### PR 5. Handle connection requests in workflows, tools, Chat and MCP

Extend the existing structured MCP reauthorization result. Carry a stable requirement reference, provider display information, connect or reconnect reason and a Bifrost-issued URL. Preserve it through immediate and queued results, live updates and reload. Check current access and the signed-in user when the link opens. Keep provider secrets out of transcripts. Distinguish admin setup, denial and outages from a recoverable personal sign-in.

Chat renders the action inline. External MCP clients receive URL elicitation when supported and a usable link in the tool error otherwise. Unattended work can request action privately from its authorized owner.

**Proof.** Test first connection, expiry and cancellation through Chat and clients with and without URL support. A forwarded link cannot authorize a different user. Exercise a workflow that creates a ticket before its calendar call fails. Reconnecting leaves exactly one ticket and explains which step failed.

### PR 6. Prompt before App launch and qualify the full journey

Check the current user's required connections before dependent calls run. Group missing requirements into a single App SDK dialog. Ask about optional actions only when invoked. Preserve unsaved input, coalesce concurrent prompts and recheck server-side after sign-in. Continue a launch or call that was blocked before it started. Never automatically replay a partially executed workflow.

**Proof.** Install the same Solution twice, open as two different users and exercise one real integration and one MCP server. Verify first use, reuse from Chat, revocation, reconnect and isolation between installs. Test an unrelated App in the same Solution. Update the authoring guide, import examples and SDK examples from the tested package.

## Starting points for implementation

Reviewed against Bifrost `b90c95f26`. These observations describe today's behavior.

- `api/bifrost/solution_definition.py` reads connection declarations by integration name. `api/src/services/solutions/capture.py` reuses installed declarations and scans workflow references for fresh captures. Both paths need round-trip coverage.
- `api/src/services/solutions/integration_template.py` selects portable OAuth fields. `integration_shells.py` skips existing integrations. `workspace_bundle_plan.py` currently classifies those matches as unchanged. Compare required fields independently of whether an existing record will be written.
- `client/src/components/solutions/CreateEditSolution.tsx` shows a connection count. `SolutionSetupWizard.tsx` and `SolutionSetupChecklist.tsx` use the integration setup state. Show the same field decisions before import and after installation.
- `client/src/components/chat/NeedsReauthCard.tsx` handles an MCP reconnect. `client/src/lib/app-sdk/use-workflow.ts` reduces failures to text. Preserve the same structured result through both paths.

Keep arbitrary user-created MCP servers and private code tools outside this work. Test each PR at its changed boundaries and record the results in the workspace handoff ledger.
