# Configure Workload JWT authentication for outbound OAuth

Bifrost reads a JWT mounted on the API and exchanges it for an access token using [RFC 7523 JWT client authentication](https://www.rfc-editor.org/rfc/rfc7523.html#section-2.2). The deployment rotates the JWT. The identity provider approves the JWT issuer, subject, and audience.

## Provision the JWT

Mount a rotating token read-only on the API containers. With a Kubernetes service account token projection, mount the directory and configure the audience required by the external identity provider. Kubernetes replaces the projected token before it expires. Leave the mount out of workflow workers and shared container configuration.

For a dedicated API-only directory, set `BIFROST_OAUTH_ASSERTION_DIRECTORY` to its absolute path. Bifrost discovers compact JWTs within that directory and shows their issuer, subject, and audience as setup hints. For AKS Workload Identity, Bifrost can discover the single file injected through `AZURE_FEDERATED_TOKEN_FILE` without a directory setting. The API uses the injected client, tenant, and authority values as hints when available. The identity provider verifies the JWT during the exchange.

The Add Identity dialog calls `GET /api/admin/workload-identities/discover` when it opens. The API checks the caller's Global Workload Identities permission, then reads candidate files from its own filesystem. Discovery requires no Kubernetes API access. It returns relative filenames and unverified issuer, subject, and audience hints. The JWT itself stays on the API.

## Approve an identity

Open **Settings → Security → Workload Identities** with **Read and Write Workload Identities** at Global. Choose **Add Identity**, pick the mounted JWT, confirm the client ID, token endpoint and scopes, and choose an allowed use. **Global Integrations** approves use by global integration connections. **MCP for an Organization** requires an organization and approves use at the exact MCP endpoint you enter. Grant this permission to credential administrators who are trusted to approve where Bifrost sends a JWT.

The same actions are available through the CLI.

```bash
bifrost admin workload-identities discover
bifrost admin workload-identities create --name "Teams Attendance"   --file entra/attendance.jwt --client-id 11111111-1111-4111-8111-111111111111   --token-endpoint https://login.microsoftonline.com/22222222-2222-4222-8222-222222222222/oauth2/v2.0/token   --scope https://graph.microsoft.com/.default
bifrost admin workload-identities list
bifrost admin workload-identities update <source-id> --name "Attendance Service"
bifrost admin workload-identities delete <source-id>
```

For MCP, include both `--organization-id` and `--resource-url`.

## Verify the connection

Open a **Client Credentials** connection, select **Workload JWT**, and pick the approved identity by name. The editor's **Add Workload Identity** link opens Settings in a new tab. The registration carries over the connection’s allowed use. For MCP it also carries over the organization and exact server URL, and prefills the OAuth token endpoint and scopes. Use **Verify and Save** to check the exchange before switching the connection.

On renewal, Bifrost reads the current file and requests a new access token. Workflows with integration access use the resulting OAuth access token through Bifrost's normal integration permission checks.


## Change or remove a registration

Open **Details** on the identity card to inspect its configuration and connections. You can rename an identity in use. To change the client ID, scopes, approved destinations, or mounted JWT on an identity that has connections, register a replacement and verify it on each connection before removing the old identity.

For an MCP connection you no longer use, **Disconnect** releases the identity and retires the stored access token. For an integration, switch to the replacement identity or remove its OAuth configuration. Once the dependency list is empty, choose **Remove** in Workload Identities.
