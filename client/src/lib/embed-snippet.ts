/** Shared, scheme-accurate snippets for iframe embed integrations. */
export function embedIframeSnippet(embedUrl: string): string {
	return `<!-- Standard: sign every query parameter except hmac with HMAC-SHA256 (hex). -->
<iframe
  src="${embedUrl}?param1=value1&hmac=COMPUTED_HMAC"
  style="width: 100%; height: 600px; border: none;"
  allow="clipboard-write"
></iframe>

<!-- HaloPSA: sign agent_id only with HMAC-SHA256 (base64). -->
<iframe
  src="${embedUrl}?agent_id=$LOGGEDINAGENTID&hmac=$_HMAC"
  style="width: 100%; height: 600px; border: none;"
  allow="clipboard-write"
></iframe>`;
}
