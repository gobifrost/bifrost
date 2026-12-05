# Deployment-provided authentication for outbound OAuth

[Issue #1576](https://github.com/gobifrost/bifrost/issues/1576) proposes using a workload-issued JWT to authenticate an existing Client Credentials connection. The deployment rotates the assertion. Bifrost reads it for each token request and continues to store and renew the returned access token through its OAuth service.

The shipped configuration format is documented in the [outbound OAuth assertion runbook](../../../docs/runbooks/outbound-oauth-assertions.md).

## Register the identity at deployment

A deployment administrator projects the issuer's rotating file into a credential volume and adds a source to a deployment-owned configuration file. This example illustrates the fields for the spike. It is a proposed contract.

```yaml
sources:
  - id: entra-attendance
    name: Teams Attendance
    profile: entra-federated
    file: entra-attendance/current.jwt
    client_id: 11111111-1111-4111-8111-111111111111
    token_endpoint: https://login.microsoftonline.com/22222222-2222-4222-8222-222222222222/oauth2/v2.0/token
    scope: https://graph.microsoft.com/.default
    allowed_targets:
      - organization_id: 33333333-3333-4333-8333-333333333333
        kind: integration
```

Resolve the file relative to the credential volume. The platform owns the read-only mount and the configuration. Keep kubelet's atomic projection and file rotation working when enforcing containment. Keep source IDs stable across deployments. Each entry authorizes a client ID, exact token endpoint, scope and target. An explicit Global target can serve a Global connection. Organization-scoped MCP connections bind at the connection, which owns their client credentials. The server template also has to support the chosen profile.

The application database stores the source ID on the authorized connection. Workflow configuration, SDK responses, job payloads, exports, diagnostics and editor responses contain no assertion or file path. Deployment-local bindings require explicit reconfiguration after import. The trusted runtime revalidates the bound source on every exchange so removing it or changing its allowed targets takes effect before the next token request.

The UI can use a read-only API that takes the authorized connection or its creation scope and returns eligible source IDs and names. Use the same permission checks on selection, save, connection testing and token acquisition. The write endpoint rejects a mismatched client, scope, endpoint or consumer binding. Resolve and validate the final request destination before opening the file and refuse redirects. Include only the selected credential in the request.

## Operator flow

Principle: User intent and task success. An operator should be able to switch an existing connection, verify the new credential and recover from a deployment problem in the same OAuth editor.

1. Keep **OAuth Flow Type** set to **Client Credentials (Service-to-Service)**. Add **Client Authentication** in the existing credential group with **Client Secret** and **Workload JWT**.
2. On **Workload JWT**, show an **Identity Source** selector populated from the scoped API. The help text reads “Your deployment administrator configures these sources.” Show the selected source's client ID and token endpoint for review in the existing positions. Keep the connection name and existing consumer bindings.
3. Use **Verify and Save** as the primary action for this authentication change. Obtain an access token with the selected source before replacing an active connection. A failed exchange keeps the previous connection active and retains the form. Commit the binding and verified access token together, fenced against concurrent edits and renewal. Existing connection status then reports the outcome. Confirm scheduled renewal before revoking the previous secret at the provider.
4. Distinguish loading sources, no sources allowed for this connection, a previously selected source missing from the deployment, and a provider rejection. Keep the selected form state while the operator corrects anything. An empty picker says “No identity sources are available for this connection. Ask your deployment administrator to register one.” A missing saved source shows **Identity Source Unavailable** with the saved display name when available. Connection tests should distinguish unavailable files from identity-provider rejection without exposing credential material or raw provider responses.

Exercise setup, testing, and recovery by keyboard at narrow and wide widths in the actual editor during implementation. This spike defines the flow and its states.

## Credential boundary and scheduled renewal

The current `oauth.refresh` PlatformJob can run in the execution worker. That worker also launches workflow code. Environment scrubbing and file permissions inside its own container are insufficient placement controls for this feature.

Mount the assertion volume only in trusted runtime services. Short API operations can use the shared exchange code in the trusted API runtime. For scheduled renewal, extend existing PlatformJob placement with a platform-only execution capability that can run trusted handlers and never starts workflow or agent code. Preserve the existing job, queue, progress and retry contract. Execution workers must be ineligible for that placement. Platforms enabling file sources need a trusted placement available before enabling scheduled refresh.

Workflow containers receive no assertion mount, source configuration, shared process namespace or equivalent path to the deployment's assertion. Treat host credential endpoints and container-management access as part of that boundary. A workflow explicitly authorized to use an integration may still receive the resulting access token under existing SDK permissions. That token carries the provider's scoped permissions. The workload assertion can authenticate the client to the token server and stays in the trusted runtime.

Route MCP initial acquisition and renewal through the same connection-owned credential resolution. Before opening an assertion file, verify the token's provider, organization, service identity and exact MCP connection binding. The server template contains placeholder client credentials today. Renewal must resolve the real connection credential. Cover secret-backed MCP initial acquisition and renewal in the same regression test set.

## Local qualification

From the worktree root, use a locally available image with Python 3:

```bash
python3 api/qualification/oauth-assertion/probe.py docker --image bifrost-debug-f349808f-api:latest
```

This representative container fixture uses a synthetic credential and a loopback mock token endpoint. It verifies initial exchange without a client secret, rereading an atomically replaced file in the same trusted process, rejecting an endpoint override and a redirect, failure when the file disappears, and denial of a direct read by a separate container running as the same UID. Production HTTPS, authorization, scheduling, Kubernetes and editor acceptance still require integration verification.


## Live Entra qualification

A temporary OIDC issuer published discovery metadata and a synthetic RSA public key. It held the private signing key in memory. The connected Entra account could read the directory but could not create an app registration. The successful run used a disposable Azure user-assigned managed identity with a federated identity credential and zero Azure role assignments.

- The first client-credentials exchange against Entra returned HTTP 200 with an access token for the Azure Resource Manager audience.
- The exchange after atomic replacement of the JWT file returned HTTP 200 with an access token.
- An assertion signed by the same issuer for an unregistered workload subject returned HTTP 401 with Entra error AADSTS700213.

The live run establishes the federated exchange and file reread. Graph access with the reporter's app, automatic Kubernetes projection, and the production integration and MCP paths remain to be verified.
