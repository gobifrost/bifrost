# Magic login links

A magic link signs an existing, eligible user in to Bifrost after they choose
**Continue**. It issues the standard browser session and refresh cookies. The
redirect can point to a Bifrost page, including an app, within the same instance.
The app's normal access rules still apply.

Magic login links are off by default. A Platform Admin can enable them under
**Settings → Security → Magic Login Links**. On hosted
deployments the switch is available when the public Bifrost URL uses HTTPS
and password MFA is optional. Turning the switch off blocks new issuance and
redemption. Existing sessions continue under the normal session policy.

The default link lifetime is 900 seconds and
can be set via `BIFROST_MAGIC_LOGIN_DEFAULT_SECONDS` or overridden per link,
between 300 and 86,400 seconds. Unused links can be revoked with
`users.revoke_magic_link(link_id)`. A redeemed link cannot be reused or used
to revoke the session it created.

The issuing actor needs **Issue Login Links** in the recipient's organization.
For a workflow, also grant **Issue Login Links** explicitly in its restricted
permissions and use an active run identity with that permission. The issuer
must have ordinary read access to an app they select for branding.

```python
from bifrost import users

link = await users.create_magic_link(
    target_user_id,
    redirect_path="/apps/review-desk",
    branding_app_slug="review-desk",
    expires_in=900,
)
```

Pass `link.url` directly to the delivery integration. Treat it as a sign-in
credential. The Users SDK registers the URL and credential for execution
redaction. At the HTTP boundary, leave request and response body capture
disabled on the issue, presentation, and redeem endpoints.

The selected app's name appears in the heading and by default in the Continue
button. The uploaded logo appears when present. `display_name` can override
the button label. Without an app, the page uses platform branding.
