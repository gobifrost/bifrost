# Deployment-provided authentication for outbound OAuth

[Issue #1576](https://github.com/gobifrost/bifrost/issues/1576) proposes using a workload-issued JWT to authenticate an existing Client Credentials connection. The deployment rotates the assertion. Bifrost reads it for each token request and continues to store and renew the returned access token through its OAuth service.

The configuration format is documented in the [outbound OAuth assertion runbook](../../../docs/runbooks/outbound-oauth-assertions.md).

## Provision the JWT and register the identity

A deployment administrator projects the issuer's rotating file into a read-only credential volume on the API and registers the source in Bifrost Settings or the CLI. Each entry authorizes a client ID, exact HTTPS token endpoint, optional OAuth scope and connection target. The source ID stays stable across deployments. An explicit Global target serves a Global integration connection. Organization-scoped MCP connections bind at the connection and also pin the MCP resource URL. The runbook contains the configuration example.

The application database stores the source ID on the authorized connection. Workflow configuration, SDK responses, job payloads, exports, diagnostics and editor responses contain no assertion or file path. Deployment-local bindings require explicit reconfiguration after import. The trusted runtime revalidates the bound source on every exchange so removing it or changing its allowed targets takes effect before the next token request.

The UI can use a read-only API that takes the authorized connection or its creation scope and returns eligible source IDs and names. Use the same permission checks on selection, save, connection testing and token acquisition. The write endpoint rejects a mismatched client, scope, endpoint or consumer binding. Resolve and validate the final request destination before opening the file and refuse redirects. Include only the selected credential in the request.

## Operator flow

Principle: User intent and task success. An operator should be able to switch an existing connection, verify the new credential and recover from a deployment problem in the same OAuth editor.

1. Keep **OAuth Flow Type** set to **Client Credentials (Service-to-Service)**. Add **Client Authentication** in the existing credential group with **Client Secret** and **Workload JWT**.
2. On **Workload JWT**, show an **Identity Source** selector populated from the scoped API. An authorized credential administrator can use **Add Workload Identity** to open registration. Show the selected source's client ID and token endpoint for review in the existing positions. Keep the connection name and existing consumer bindings.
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

The live retest used the vendor-neutral JWT exchange function. It read the original and replacement JWT from the credential directory, obtained access tokens from Entra, and rejected an unregistered subject. The retest used an Azure Resource Manager scope and removed the disposable identity afterwards.
