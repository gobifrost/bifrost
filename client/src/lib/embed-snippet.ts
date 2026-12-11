/** Shared, scheme-accurate snippets for iframe embed integrations. */
export type EmbedHmacScheme = "shopify" | "halopsa" | "standard_v2";

export function embedIframeSnippet(embedUrl: string, scheme: EmbedHmacScheme): string {
	if (scheme === "halopsa") return `<!-- HaloPSA: sign agent_id only with HMAC-SHA256 (base64). -->
<iframe
  src="${embedUrl}?agent_id=$LOGGEDINAGENTID&hmac=$_HMAC"
  style="width: 100%; height: 600px; border: none;"
  allow="clipboard-write"
></iframe>`;
	if (scheme === "standard_v2") return `<!-- Standard V2: sign all decoded query parameters using the length-framed contract in docs/runbooks/embed-signing.md. -->
<iframe src="${embedUrl}?param1=value1&hmac=COMPUTED_HMAC" style="width: 100%; height: 600px; border: none;" allow="clipboard-write"></iframe>`;
	return `<!-- Standard: sign every query parameter except hmac with HMAC-SHA256 (hex). -->
<iframe
  src="${embedUrl}?param1=value1&hmac=COMPUTED_HMAC"
  style="width: 100%; height: 600px; border: none;"
  allow="clipboard-write"
></iframe>
`;
}
