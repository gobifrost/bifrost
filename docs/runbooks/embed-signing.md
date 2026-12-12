# Embed signing

Each app or form embed secret sets **Signed Fields**, which decides what its
signature covers and which query values may enter verified `context.embed`.
Keep the shared secret on the trusted server that builds the link; never put
it in browser code. A signature does not provide expiry or replay prevention.

Every active secret can independently authorize a request, so use a separate
secret for each signer.

## All Fields

The signature covers every query parameter except `hmac`, and every signed
parameter enters verified context.

1. Take each decoded query name and value except `hmac`.
2. Escape them, replacing `%` first:
   - in names and values: `%` with `%25`, then `&` with `%26`;
   - in names only: `=` with `%3D`.
3. Sort the parameters by name and join them as `name=value` pairs separated
   by `&`.
4. Compute HMAC-SHA256 over the UTF-8 bytes of that string with the UTF-8
   bytes of the shared secret, and send the lowercase hexadecimal digest as
   `hmac`.

Values without `%` or `&`, and names without `%`, `&`, or `=`, are unchanged
by step 2, so their signatures are the same as plain `name=value` joining.
Sign exactly the values you send, before URL encoding.

Test vectors with secret `example-secret` (fields exclude `hmac`):

| Fields | HMAC-SHA256 hex |
| --- | --- |
| `{}` | `39c03ddd7ffd888623a2a2d4439cf722a5cba27ca1f32753975b8dfa0b46f991` |
| `{"agent_id":"42","name":"Bob"}` | `31aa5b62ae3966268751d609e7f7aa6bb9d6bdeea6bbe5725c6ae33d7d77d1a0` |
| `{"name":"x&tier=gold"}` | `8262477acc073fc041a151549a5bd9b253f359b6fd6bf91604036f1878453770` |
| `{"name":"x","tier":"gold"}` | `50f8294a6baac39571f2c529781006dafa4460892a9115ef6ef90d000eecdca2` |
| `{"a=b":"x&y","empty":"","pct":"100%"}` | `fc893835ae753344fb83c7433ec17bc7b7d5634f89538ec0daa627f763da9dcf` |

## One Field

The signature covers only the raw UTF-8 value of the named field (for
example `agent_id`). Compute HMAC-SHA256 over that value with the shared
secret and send the base64 digest as `hmac`, URL-encoded in the link.

Only the named field enters verified context. Every other query value is
untrusted input: validate it and check access in the workflow before using it.
HaloPSA custom tabs use One Field with `agent_id`.

Test vector: secret `example-secret`, value `42` →
`yRe5jbR3B4+lYbNY9mgYmwuuYVvIxQIqF+rvRcJMC1c=`.

## API

Embed secret requests take `signed_field`: `null` (or omitted) for All Fields,
or the field name for One Field. The field name must not be empty, have
surrounding whitespace, or be `hmac`. On update, omit `signed_field` to keep
the current setting and send `null` to switch to All Fields.

The deprecated `hmac_scheme` input is still accepted: `shopify` means All
Fields and `halopsa` means One Field with `agent_id`. A request that sends
both must agree. Responses include `signed_field` and the derived
`hmac_scheme`.
