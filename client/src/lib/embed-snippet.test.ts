import { describe, expect, it } from "vitest";
import { embedIframeSnippet } from "./embed-snippet";

describe("embedIframeSnippet", () => {
	it("includes scheme-correct standard and HaloPSA URLs", () => {
		const snippet = embedIframeSnippet("https://bifrost.test/embed/apps/example");
		expect(snippet).toContain("?param1=value1&hmac=COMPUTED_HMAC");
		expect(snippet).toContain("?agent_id=$LOGGEDINAGENTID&hmac=$_HMAC");
		expect(snippet).toContain("base64");
	});
});
