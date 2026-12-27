import { beforeEach, describe, expect, it, vi } from "vitest";
import {
	authenticateWithPasskey,
	deletePasskey,
	getPasskeys,
	registerInviteWithPasskey,
	registerPasskey,
	setupWithPasskey,
} from "./passkeys";
import {
	startAuthentication,
	startRegistration,
} from "@simplewebauthn/browser";
import { authFetch } from "@/lib/api-client";

vi.mock("@simplewebauthn/browser", () => ({
	browserSupportsWebAuthn: vi.fn(() => true),
	browserSupportsWebAuthnAutofill: vi.fn(() => Promise.resolve(true)),
	startAuthentication: vi.fn(),
	startRegistration: vi.fn(),
}));

vi.mock("@/lib/api-client", () => ({ authFetch: vi.fn() }));

describe("registerInviteWithPasskey", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		vi.mocked(startRegistration).mockResolvedValue({
			id: "credential-id",
		} as Awaited<ReturnType<typeof startRegistration>>);
	});

	it("creates a passkey from an invite token and returns login tokens", async () => {
		const fetchMock = vi
			.fn()
			.mockResolvedValueOnce({
				ok: true,
				json: async () => ({ options: { challenge: "abc" } }),
			})
			.mockResolvedValueOnce({
				ok: true,
				json: async () => ({
					user_id: "user-1",
					email: "invitee@example.com",
					access_token: "access",
					refresh_token: "refresh",
				}),
			});
		vi.stubGlobal("fetch", fetchMock);

		const result = await registerInviteWithPasskey("invite-token");

		expect(fetchMock).toHaveBeenNthCalledWith(
			1,
			"/auth/register-from-invite/passkey/options",
			expect.objectContaining({
				method: "POST",
				body: JSON.stringify({ token: "invite-token" }),
			}),
		);
		expect(startRegistration).toHaveBeenCalledWith({
			optionsJSON: { challenge: "abc" },
		});
		expect(fetchMock).toHaveBeenNthCalledWith(
			2,
			"/auth/register-from-invite/passkey/verify",
			expect.objectContaining({
				method: "POST",
				credentials: "same-origin",
				body: JSON.stringify({
					token: "invite-token",
					credential: { id: "credential-id" },
					device_name: undefined,
				}),
			}),
		);
		expect(result.access_token).toBe("access");
	});

	it("surfaces invite option errors before starting browser registration", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn().mockResolvedValue({
				ok: false,
				json: async () => ({ detail: "Invite expired" }),
			}),
		);

		await expect(registerInviteWithPasskey("expired")).rejects.toThrow(
			"Invite expired",
		);
		expect(startRegistration).not.toHaveBeenCalled();
	});
});

describe("setupWithPasskey", () => {
	it("creates the first account from a new passkey", async () => {
		vi.mocked(startRegistration).mockResolvedValue({
			id: "credential-id",
		} as Awaited<ReturnType<typeof startRegistration>>);
		const tokens = { user_id: "user-1", access_token: "access" };
		const fetchMock = vi
			.fn()
			.mockResolvedValueOnce(
				Response.json({
					registration_token: "registration",
					options: { challenge: "abc" },
				}),
			)
			.mockResolvedValueOnce(Response.json(tokens));
		vi.stubGlobal("fetch", fetchMock);

		await expect(
			setupWithPasskey("ada@example.com", "Ada", "Laptop"),
		).resolves.toEqual(tokens);

		expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
			"/auth/setup/passkey/options",
			"/auth/setup/passkey/verify",
		]);
		expect(startRegistration).toHaveBeenCalledWith({
			optionsJSON: { challenge: "abc" },
		});
		expect(JSON.parse(fetchMock.mock.calls[1]![1].body)).toEqual({
			registration_token: "registration",
			credential: { id: "credential-id" },
			device_name: "Laptop",
		});
	});
});

describe("browser passkey errors", () => {
	const browserError = (name: string) =>
		Object.assign(new Error("browser text"), { name });

	beforeEach(() => {
		const options = async () =>
			Response.json({ options: { challenge: "abc" } });
		vi.stubGlobal("fetch", vi.fn(options));
		vi.mocked(authFetch).mockImplementation(options);
	});

	it.each([
		["first-time setup", () => setupWithPasskey("ada@example.com")],
		["an invite", () => registerInviteWithPasskey("invite-token")],
	])("explains why %s could not create a passkey", async (_name, create) => {
		for (const [name, message] of [
			[
				"NotAllowedError",
				"Passkey creation was cancelled or not allowed",
			],
			[
				"InvalidStateError",
				"This passkey is already registered on this device",
			],
			[
				"NotSupportedError",
				"Your browser or device does not support passkeys",
			],
			["SecurityError", "browser text"],
		] as const) {
			vi.mocked(startRegistration).mockRejectedValueOnce(
				browserError(name),
			);
			await expect(create()).rejects.toThrow(message);
		}
	});

	it("keeps the separate wording for adding a passkey and signing in", async () => {
		vi.mocked(startRegistration).mockRejectedValue(
			browserError("NotAllowedError"),
		);
		vi.mocked(startAuthentication).mockRejectedValue(
			browserError("NotAllowedError"),
		);

		await expect(registerPasskey()).rejects.toThrow(
			"Passkey registration was cancelled or not allowed",
		);
		await expect(authenticateWithPasskey()).rejects.toThrow(
			"Passkey authentication was cancelled or not allowed",
		);
	});
});

describe("passkey management", () => {
	it("lists and deletes passkeys", async () => {
		vi.mocked(authFetch)
			.mockResolvedValueOnce(Response.json({ passkeys: [], count: 0 }))
			.mockResolvedValueOnce(Response.json({ deleted: true }))
			.mockResolvedValueOnce(
				Response.json({ detail: "Not found" }, { status: 404 }),
			);

		await expect(getPasskeys()).resolves.toEqual({
			passkeys: [],
			count: 0,
		});
		await expect(deletePasskey("passkey-1")).resolves.toEqual({
			deleted: true,
		});
		await expect(deletePasskey("passkey-1")).rejects.toThrow("Not found");
		expect(authFetch).toHaveBeenLastCalledWith("/auth/passkeys/passkey-1", {
			method: "DELETE",
		});
	});
});
