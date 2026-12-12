import { describe, expect, it } from "vitest";
import {
	ALL_FIELDS,
	embedIframeSnippet,
	signedFieldError,
	signedFieldFromChoice,
	signedFieldsLabel,
} from "./embed-snippet";

const url = "https://bifrost.test/embed/apps/example";

describe("embedIframeSnippet", () => {
	it("describes the escaped all-fields signature", () => {
		const snippet = embedIframeSnippet(url, ALL_FIELDS);
		expect(snippet).toContain(`src="${url}?param1=value1&hmac=COMPUTED_HMAC"`);
		expect(snippet).toContain("(hex)");
		expect(snippet).toContain('"&" as "%26"');
		expect(snippet).toContain('"=" as "%3D" in keys');
	});

	it("signs only the named field with base64 for one field", () => {
		const snippet = embedIframeSnippet(url, { mode: "one", field: "agent_id" });
		expect(snippet).toContain(`src="${url}?agent_id=VALUE&hmac=COMPUTED_HMAC"`);
		expect(snippet).toContain("raw value of agent_id with HMAC-SHA256 (base64)");
		expect(snippet).toContain("Other link values are not verified.");
	});

	it("encodes the field name and shows a placeholder before one is entered", () => {
		expect(embedIframeSnippet(url, { mode: "one", field: "a&b" })).toContain("?a%26b=VALUE");
		expect(embedIframeSnippet(url, { mode: "one", field: " " })).toContain("?FIELD_NAME=VALUE");
	});
});

describe("signed field helpers", () => {
	it("maps choices to the API value", () => {
		expect(signedFieldFromChoice(ALL_FIELDS)).toBeNull();
		expect(signedFieldFromChoice({ mode: "one", field: " ticket_id " })).toBe("ticket_id");
	});

	it("validates one-field names", () => {
		expect(signedFieldError(ALL_FIELDS)).toBeNull();
		expect(signedFieldError({ mode: "all", field: "hmac" })).toBeNull();
		expect(signedFieldError({ mode: "one", field: "agent_id" })).toBeNull();
		expect(signedFieldError({ mode: "one", field: "  " })).toBe("Enter the field to sign.");
		expect(signedFieldError({ mode: "one", field: "hmac" })).toMatch(/cannot be signed/);
		expect(signedFieldError({ mode: "one", field: "x".repeat(256) })).toMatch(/255/);
	});

	it("labels secrets by what they sign", () => {
		expect(signedFieldsLabel(null)).toBe("All Fields");
		expect(signedFieldsLabel("agent_id")).toBe("agent_id");
	});
});
