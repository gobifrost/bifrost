import { beforeEach, describe, expect, it, vi } from "vitest";

import {
	clearPreferredSsoRedirectAttempt,
	getAuthStatus,
	getOAuthProviders,
	hashOAuthState,
	initOAuth,
	PREFERRED_SSO_REDIRECT_ATTEMPTED_KEY,
	registerFromInvite,
	registerUser,
} from "./auth";

describe("auth service", () => {
	beforeEach(() => {
		sessionStorage.clear();
		vi.restoreAllMocks();
	});

	it("loads the public login policy", async () => {
		const status = {
			needs_setup: false,
			password_login_enabled: true,
			mfa_required_for_password: false,
			oauth_providers: [],
			auto_redirect_to_sso: true,
			default_sso_provider: "microsoft" as const,
		};
		vi.spyOn(globalThis, "fetch").mockResolvedValue(
			new Response(JSON.stringify(status), { status: 200 }),
		);

		await expect(getAuthStatus()).resolves.toEqual(status);
		expect(fetch).toHaveBeenCalledWith("/auth/status");
	});

	it("clears the one-attempt guard after authentication", () => {
		sessionStorage.setItem(PREFERRED_SSO_REDIRECT_ATTEMPTED_KEY, "true");

		clearPreferredSsoRedirectAttempt();

		expect(
			sessionStorage.getItem(PREFERRED_SSO_REDIRECT_ATTEMPTED_KEY),
		).toBeNull();
	});

	it("lists the sign-in providers from the auth status", async () => {
		const providers = [{ name: "microsoft" }];
		vi.spyOn(globalThis, "fetch").mockResolvedValue(
			Response.json({ oauth_providers: providers }),
		);

		await expect(getOAuthProviders()).resolves.toEqual(providers);
	});

	it("starts an OAuth sign-in with an encoded redirect", async () => {
		const init = { authorization_url: "https://idp.example.com" };
		vi.spyOn(globalThis, "fetch")
			.mockResolvedValueOnce(Response.json(init))
			.mockResolvedValueOnce(new Response(null, { status: 500 }));

		await expect(
			initOAuth("microsoft", "https://app.example.com/callback?a=b"),
		).resolves.toEqual(init);
		expect(fetch).toHaveBeenCalledWith(
			"/auth/oauth/init/microsoft?redirect_uri=https%3A%2F%2Fapp.example.com%2Fcallback%3Fa%3Db",
		);
		await expect(initOAuth("microsoft", "/")).rejects.toThrow(
			"Failed to initialize OAuth",
		);
	});

	it("hashes the OAuth state with SHA-256", async () => {
		await expect(hashOAuthState("abc")).resolves.toBe(
			"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
		);
	});

	it.each([
		[
			"a new user",
			() => registerUser("ada@example.com", "secret", "Ada"),
			"/auth/register",
			{ email: "ada@example.com", password: "secret", name: "Ada" },
		],
		[
			"an invited user",
			() => registerFromInvite("invite-token", "secret"),
			"/auth/register-from-invite",
			{ token: "invite-token", password: "secret" },
		],
	])("registers %s", async (_name, register, url, body) => {
		vi.spyOn(globalThis, "fetch")
			.mockResolvedValueOnce(new Response(null, { status: 201 }))
			.mockResolvedValueOnce(
				Response.json({ detail: "Email taken" }, { status: 400 }),
			)
			.mockResolvedValueOnce(new Response("oops", { status: 500 }));

		await expect(register()).resolves.toBeUndefined();
		expect(fetch).toHaveBeenCalledWith(url, {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify(body),
		});
		await expect(register()).rejects.toThrow("Email taken");
		await expect(register()).rejects.toThrow("Registration failed");
	});
});
