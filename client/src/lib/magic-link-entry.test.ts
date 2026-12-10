import { afterEach, expect, it, vi } from "vitest";

afterEach(() => {
	window.history.replaceState(null, "", "/");
	vi.resetModules();
});

it("captures and clears the credential before mounting the sign-in page", async () => {
	window.history.replaceState(
		null,
		"",
		"/auth/magic-link?display_name=untrusted#token=fake-local-credential",
	);
	const entry = await import("./magic-link-entry");
	expect(entry.isMagicLinkEntry).toBe(true);
	expect(entry.magicLinkCredential).toBe("fake-local-credential");
	expect(window.location.hash).toBe("");
	expect(window.location.search).toBe("?display_name=untrusted");
});

it("leaves unrelated app fragments alone", async () => {
	window.history.replaceState(
		null,
		"",
		"/apps/example#embed_token=fake-embed",
	);
	const entry = await import("./magic-link-entry");
	expect(entry.isMagicLinkEntry).toBe(false);
	expect(entry.magicLinkCredential).toBeUndefined();
	expect(window.location.hash).toBe("#embed_token=fake-embed");
});
