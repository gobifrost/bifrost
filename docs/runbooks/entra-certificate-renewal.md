# Microsoft Entra certificate renewal

Use **Microsoft Entra Certificate** for an integration with the Client Credentials flow in the public Azure cloud. Choose **Private Key JWT** for other providers or for manual certificate management. Both modes renew access tokens. Only the Entra preset rotates certificates.

## Set up the connection

1. In the app registration’s **Overview**, copy the application (client) ID and directory (tenant) ID from the home tenant.
2. Enter those IDs in Bifrost. **Advanced** defaults to the Microsoft Graph scope. For another resource, enter its application ID URI followed by `/.default`. Grant the app the permissions its workload needs on that resource.
3. Choose **Generate Certificate** and download the public certificate. Bifrost encrypts the private key on the server. The setup draft expires after 30 minutes. If the tenant requires a certificate from a particular issuer, check its policy before using a self-signed certificate.
4. In **Certificates & secrets → Certificates**, upload the downloaded `.cer` file. Return to Bifrost and choose **Verify and Save**. Verification requests a token for the selected resource. It cannot confirm that future key changes will be allowed by tenant policy.
5. Bifrost tries to [look up the application object ID](https://learn.microsoft.com/en-us/graph/api/application-get?view=graph-rest-1.0) by client ID. If this fails, copy **Object ID** from the app registration’s **Overview** and verify again. The enterprise application has a different object ID. The certificate stays in the form. No extra directory permission is needed for manual entry.
6. Open **Default OAuth** to see the token expiry, certificate expiry and next renewal date. After the first successful rotation, the connection also shows when it last renewed.

For an existing certificate, choose **Use Existing Certificate**. Drop an unencrypted RSA private key in PEM format and the matching public certificate in PEM or DER format into the two boxes. Subsequent automatic renewals use self-signed certificates. To edit other settings, leave the saved key in place.

## Other providers

Select **Private Key JWT** and generate a certificate or upload an existing credential. Download the public certificate in PEM format, or open **Advanced** for public key and JWKS downloads. Set the algorithm and any provider-assigned key ID before exporting JWKS. The assertion audience defaults to the token URL. When you supply a certificate, Bifrost computes its SHA-256 thumbprint. A provider that identifies keys by ID alone can use an uploaded private key without a certificate.

Register the public material with the provider and choose **Verify and Save**. If the provider rejects the new key, the working connection stays in place. A token URL containing a placeholder such as `{entity_id}` is resolved when the mapping is used. A downloaded JWKS is a snapshot. Replace the certificate manually before expiry. Bifrost warns when 30 days remain.

## Permissions and recovery

Microsoft documents a self-service exception for [addKey](https://learn.microsoft.com/en-us/graph/api/application-addkey?view=graph-rest-1.0) and [removeKey](https://learn.microsoft.com/en-us/graph/api/application-removekey?view=graph-rest-1.0). The application can rotate its own keys without additional Graph application permissions. Bifrost obtains a Graph token and signs a [proof of possession](https://learn.microsoft.com/en-us/graph/application-rollkey-prooftoken) with a currently valid credential.

The automatic OAuth maintenance job begins renewal 30 days before expiry. Bifrost stores the encrypted replacement key before registering the public certificate. If Graph's response is lost, the next sweep checks the registered certificates before repeating the request. If Bifrost cannot read that list or the old certificate has expired, it tries the staged key directly. Bifrost switches only after the replacement obtains a token for the configured API.

Bifrost waits 24 hours before removing a previous key that it registered via Graph. The initial manually uploaded certificate expires in place because another service might use it. A recovered certificate also expires in place if Graph could not supply its key ID. Git sync and workspace imports preserve a managed registration even when the import specifies a different authentication method. Use the connection editor to change that registration.

With the default Full Access setting, a workflow can use the access token within its existing organization reach. The private key stays in Bifrost. If a short-lived access token expires between scheduled sweeps, an authorized workflow can obtain a fresh token on demand. Manually requesting a stored credential's token from **Default OAuth** requires the separate Bifrost **Secrets Reader** role.

A failed step appears on the connection and triggers an administrator notification. Check the app registration IDs, certificate validity, tenant policies and access to Microsoft Graph. If the active certificate has expired or been removed, generate and upload a new certificate manually. Recheck the connection after saving.
