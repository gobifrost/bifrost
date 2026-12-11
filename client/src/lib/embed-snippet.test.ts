import { describe, expect, it } from "vitest";
import { embedIframeSnippet } from "./embed-snippet";

describe("embedIframeSnippet", () => {
	it("includes scheme-correct standard and HaloPSA URLs", () => {
		const snippet = embedIframeSnippet("https://bifrost.test/embed/apps/example", "shopify");
		expect(snippet).toContain("?param1=value1&hmac=COMPUTED_HMAC");
		expect(embedIframeSnippet("https://bifrost.test/embed/apps/example", "standard_v2")).toContain("Standard V2");
		expect(snippet).not.toContain("agent_id=$LOGGEDINAGENTID");
		expect(embedIframeSnippet("https://bifrost.test/embed/apps/example", "halopsa")).toContain("?agent_id=$LOGGEDINAGENTID&hmac=$_HMAC");
	});
});
