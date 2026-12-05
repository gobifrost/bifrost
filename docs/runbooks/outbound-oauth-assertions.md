# Outbound OAuth Client Assertions

An existing OAuth client credentials connection can obtain access tokens using a
short-lived JWT that the deployment provides. The external authorization server
validates the workload JWT and issues an access token for the existing client ID.
Bifrost uses the connection's existing access-token storage, permissions and
consumer bindings.

## Bind an existing connection

1. Register the workload's issuer, subject and audience with the authorization
   server for the existing client. For Entra's public cloud, see the
   [federated credential trust setup](https://learn.microsoft.com/en-us/entra/workload-id/workload-identity-federation-create-trust)
   and [client credentials request](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-client-creds-grant-flow#third-case-access-token-request-with-a-federated-credential).
2. Provision a read-only, rotating JWT file in the trusted token runtime. The file
   contains a compact signed JWT with an expiration. For Kubernetes, mount the
   projected volume itself so that the kubelet's rotations reach the reader.
   Keep the file outside workflow-execution filesystems. A process that can read
   the file can present the workload's assertion.
3. In the trusted Bifrost runtime, set `BIFROST_OUTBOUND_OAUTH_ASSERTIONS` to a
   JSON object keyed by the existing OAuth provider UUID. The integration OAuth
   metadata endpoint, `GET /api/integrations/{integration_id}/oauth`, returns
   that UUID as `id`. Match the effective token's organization, client, resolved
   HTTPS token URL, ordered scopes, and OAuth audience. Use `null` for a global
   token. An organization-scoped token requires its exact organization UUID.
   Use a dedicated OAuth provider. Configuring its UUID selects assertion
   authentication for that provider and rejects refreshes for any other scope
   on it. Providers with independent token rows for multiple organizations
   require a different deployment layout for this first slice.
4. Apply the same binding metadata to every component that resolves or refreshes
   that connection. Mount the file only in components qualified to hold the
   assertion. Refresh the existing connection and verify MCP or the intended
   integration using its normal access token. The binding is deployment
   configuration and does not travel in Solution exports.

Scheduled refresh uses a platform job. The standard Compose worker also executes
workflows, so a file mounted there is reachable by code running in that worker.
Use an isolated refresh runtime for scheduled assertion exchange. A shared worker
can carry the binding metadata to prevent falling back to the old credential.
Without the file, refresh attempts on that worker fail. Verify where refreshes
execute before opting in.

Example setting with illustrative IDs and endpoint:

```json
{
  "11111111-1111-4111-8111-111111111111": {
    "organization_id": null,
    "client_id": "22222222-2222-4222-8222-222222222222",
    "token_url": "https://login.microsoftonline.com/33333333-3333-4333-8333-333333333333/oauth2/v2.0/token",
    "token_file": "/run/bifrost/assertions/graph.jwt",
    "scopes": ["https://graph.microsoft.com/.default"]
  }
}
```

The assertion's JWT audience is set by the workload issuer and must match the
external provider's trust. The optional `audience` property in this setting
matches the connection's existing OAuth request parameter.

## Renewal and rollback

A deployed binding uses the shared OAuth refresh path. SDK reads use the access
token already stored for the authorized connection. For assertion-bound
connections, the SDK rejects a caller-supplied scope override. A templated
token endpoint requires a stored token for the SDK caller's effective
organization and resolved endpoint. An existing MCP service-token binding must
use the same client ID as the OAuth provider. The OAuth connection refresh API
refreshes the token at the provider's organization scope. For an
organization-scoped token on a global provider, use the authorized
`integration.oauth.refresh()` under the token's organization in a trusted
runtime, or allow the token to renew through scheduled refresh or MCP dispatch
in an appropriately configured runtime. Direct MCP activation for a bound
connection is unavailable in this slice. User-delegated tokens stay outside
assertion refresh.

The exchange sends only the assertion. It refuses redirects and reports failures
without raw provider response text. After a transient HTTP or network failure,
a retry requires a different, unexpired assertion. If the file has not rotated
yet, Bifrost reports that a fresh assertion is unavailable. This file-based
profile is intended for providers that accept the deployment's rotation cadence.

Verify an assertion-backed refresh before retiring the former credential with the
external provider. The existing database credential is retained in this first
slice for rollback. Removing the deployment binding re-enables the prior
client-secret method, which requires a valid secret. Provisioning a new
connection directly in assertion mode and clearing a retired stored secret are
follow-up work under [#1576](https://github.com/gobifrost/bifrost/issues/1576).
