# Configure Workload JWT authentication for outbound OAuth

Workload JWT lets Bifrost authenticate an existing Client Credentials connection with a deployment-issued JWT. Bifrost exchanges the JWT for an access token and stores and renews the access token through the same OAuth connection. Microsoft Entra federated credentials are the supported profile.

## Configure Entra and the deployment

1. Keep the client ID and API grants on the existing Entra app registration. Configure its federated credential to trust the workload's issuer, subject, and audience. For Kubernetes, use the dedicated service account and projected token for the Bifrost API deployment.
2. Mount a directory read-only on every Bifrost API replica. Put the rotating assertion file and `registry.json` in that directory, and set `BIFROST_OAUTH_ASSERTION_DIRECTORY` to the absolute mount directory **on the API deployment only**. Keep the volume and environment variable outside shared configuration inherited by execution workers. Use the issuer's supported rotation mechanism. For Kubernetes, project the token as a directory so the platform can replace the token file.
3. Register a stable source ID and the exact client ID, tenant token endpoint, and OAuth scope. Grant only the intended connection targets. Use `GLOBAL` for a Global integration OAuth connection. For an organization-managed MCP service connection, use the organization's UUID and set `resource_url` to the exact approved MCP endpoint.

Example `registry.json` for a Global integration:

```json
{
  "sources": [
    {
      "id": "teams-attendance",
      "name": "Teams Attendance",
      "profile": "entra-federated",
      "file": "entra/current.jwt",
      "client_id": "11111111-1111-4111-8111-111111111111",
      "token_endpoint": "https://login.microsoftonline.com/22222222-2222-4222-8222-222222222222/oauth2/v2.0/token",
      "scope": "https://graph.microsoft.com/.default",
      "allowed_targets": [
        { "organization_id": "GLOBAL", "kind": "integration" }
      ]
    }
  ]
}
```

For MCP, use `"kind": "mcp"` and an organization ID in `allowed_targets`. Add a `resource_url` such as `https://mcp.example.com/mcp` to the source. A source can authorize multiple organizations only when the same workload identity and endpoint are intended for all of them.

## Connect and verify

1. Open the existing Client Credentials connection, select **Workload JWT**, and pick the identity by name.
2. Check the displayed client details and choose **Verify and Save**. Verification exchanges the current JWT for an access token. If it fails, the current connection stays active and the editor retains the pending changes.
3. Confirm that the connection still works after an access-token renewal. Then revoke the previous client secret at Entra if nothing else uses it.

Bifrost reads the current JWT for each new token exchange. The API runs trusted token renewal jobs through the platform job queue while ordinary workflow workers run without the assertion mount. Workflows that are authorized to use an integration can receive its resulting access token through the existing SDK permission checks.

If a source is unavailable, check its target, mount and current file projection on every API replica. If Entra rejects the assertion, check the issuer, subject, audience and token expiry in the identity provider. The editor and platform job report credential availability and provider rejection without returning the JWT or raw upstream errors. An MCP endpoint change requires verification against a source registered for the new endpoint.
