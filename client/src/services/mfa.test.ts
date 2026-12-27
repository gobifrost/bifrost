import { beforeEach, describe, expect, it, vi } from "vitest";

const { authFetch } = vi.hoisted(() => ({ authFetch: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ authFetch }));

import { mfaService } from "./mfa";

const headers = { "Content-Type": "application/json" };
const calls = [
	{
		name: "getMFAStatus",
		run: () => mfaService.getMFAStatus(),
		request: ["/auth/mfa/status"],
		fallback: "Failed to get MFA status",
	},
	{
		name: "setupTOTP",
		run: () => mfaService.setupTOTP(),
		request: ["/auth/mfa/totp/setup", { method: "POST" }],
		fallback: "Failed to initialize TOTP setup",
	},
	{
		name: "verifyTOTPSetup",
		run: () => mfaService.verifyTOTPSetup("123456"),
		request: [
			"/auth/mfa/totp/verify",
			{
				method: "POST",
				headers,
				body: JSON.stringify({ code: "123456" }),
			},
		],
		fallback: "Invalid verification code",
	},
	{
		name: "regenerateRecoveryCodes",
		run: () => mfaService.regenerateRecoveryCodes("123456"),
		request: [
			"/auth/mfa/recovery-codes/regenerate",
			{
				method: "POST",
				headers,
				body: JSON.stringify({ mfa_code: "123456" }),
			},
		],
		fallback: "Failed to regenerate recovery codes",
	},
];

beforeEach(() => authFetch.mockReset());

describe("mfaService", () => {
	it.each(calls)("$name returns the response", async ({ run, request }) => {
		authFetch.mockResolvedValue(new Response('{"ok":true}'));

		await expect(run()).resolves.toEqual({ ok: true });
		expect(authFetch).toHaveBeenCalledWith(...request);
	});

	it.each(calls)(
		"$name shows the server's reason or its own message",
		async ({ run, fallback }) => {
			authFetch
				.mockResolvedValueOnce(
					new Response('{"detail":"Try later"}', { status: 429 }),
				)
				.mockResolvedValueOnce(new Response("oops", { status: 500 }));

			await expect(run()).rejects.toThrow("Try later");
			await expect(run()).rejects.toThrow(fallback);
		},
	);

	it("removes MFA with the caller's proof", async () => {
		authFetch
			.mockResolvedValueOnce(new Response(null, { status: 204 }))
			.mockResolvedValueOnce(new Response("oops", { status: 500 }));
		const proof = { mfa_code: "123456" };

		await expect(mfaService.removeMFA(proof)).resolves.toBeUndefined();
		expect(authFetch).toHaveBeenCalledWith("/auth/mfa", {
			method: "DELETE",
			headers,
			body: JSON.stringify(proof),
		});
		await expect(mfaService.removeMFA(proof)).rejects.toThrow(
			"Failed to remove MFA",
		);
	});
});
