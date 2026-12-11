# Embed signing contracts

App and form embed secrets select one scheme each. Select **Standard V2** (`standard_v2`) explicitly for both the secret and its signer; existing Standard (`shopify`) and HaloPSA secrets retain their current schemes. There is no automatic fallback. Use a distinct secret per scheme, since any other active secret can independently authorize a request.

To migrate an existing Standard embed, create a separate Standard V2 secret,
update the trusted signer to use the new secret and format, and verify that an
embedded app or form opens with a URL produced by that signer. Revoke the
legacy secret after all callers using it have switched.

For Standard V2, build a URL query with unique decoded names, including exactly one `hmac`. Duplicate names (including duplicate `hmac`) are rejected after URL decoding. Use normal UTF-8 URL encoding for names and values; `+` decodes to space. Sign every decoded name and value except `hmac`, including presentation parameters. Do not normalize Unicode. Sort names by their UTF-8 bytes in ascending lexicographic order. Encode the following bytes:

1. ASCII `bifrost-embed-standard-v2`, followed by one zero byte.
2. Number of signed fields as an unsigned 32-bit big-endian integer.
3. For each sorted field: unsigned 32-bit big-endian UTF-8 byte length of the name, name bytes, unsigned 32-bit big-endian UTF-8 byte length of the value, value bytes.

Compute HMAC-SHA256 over those bytes using the UTF-8 bytes of the shared secret; send the lowercase hexadecimal digest as `hmac`. The signer must construct and sign exactly the values sent, before URL encoding. Keep the secret on the trusted server, never in browser code. The signature does not itself provide expiry or replay prevention.

These benign vectors use UTF-8 secret `example-secret` and decoded fields (excluding `hmac`):

| Fields | HMAC-SHA256 hex |
| --- | --- |
| `{}` | `34b1bff14b1be589d3aca9212de03a5b00fa1795c30e72b9ff349c368ca7a22c` |
| `{"agent_id":"42","name":"Zoë & 李"}` | `aeaa845b0b2e03ed0c046223d598421412ef35aa874874436a3ceb6c00dc22d7` |
| `{"a=b":"x&y","empty":""}` | `804e503fdc77331aeb4da975c9a688f3f59e7331c261bd6b2c710cdc7933c405` |

Legacy Standard joins decoded sorted fields as `key=value` separated by `&` and signs the UTF-8 result with hex HMAC-SHA256. Existing independently implemented signers may encode these fields differently; adopting V2 requires changing the signer and selecting V2 for its secret. HaloPSA signs only the UTF-8 `agent_id` value with base64 HMAC-SHA256; only `agent_id` enters verified context.
