import { beforeEach, describe, expect, it, vi } from "vitest";

const { authFetch } = vi.hoisted(() => ({ authFetch: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ authFetch }));

import { profileService } from "./profile";

const headers = { "Content-Type": "application/json" };

beforeEach(() => authFetch.mockReset());

describe("profileService", () => {
	it("loads and updates the profile", async () => {
		const profile = { id: "user-1", name: "Ada" };
		authFetch.mockImplementation(
			async () => new Response(JSON.stringify(profile)),
		);

		await expect(profileService.getProfile()).resolves.toEqual(profile);
		await expect(
			profileService.updateProfile({ name: "Ada" }),
		).resolves.toEqual(profile);

		expect(authFetch).toHaveBeenNthCalledWith(1, "/api/profile");
		expect(authFetch).toHaveBeenNthCalledWith(2, "/api/profile", {
			method: "PATCH",
			headers,
			body: JSON.stringify({ name: "Ada" }),
		});
	});

	it("sends the current password only when there is one", async () => {
		authFetch.mockImplementation(
			async () => new Response(null, { status: 204 }),
		);

		await profileService.changePassword("old", "new");
		await profileService.changePassword(null, "new");

		expect(authFetch.mock.calls).toEqual([
			[
				"/api/profile/password",
				{
					method: "POST",
					headers,
					body: JSON.stringify({
						new_password: "new",
						current_password: "old",
					}),
				},
			],
			[
				"/api/profile/password",
				{
					method: "POST",
					headers,
					body: JSON.stringify({ new_password: "new" }),
				},
			],
		]);
	});

	it.each([
		["get profile", () => profileService.getProfile()],
		["update profile", () => profileService.updateProfile({})],
		["change password", () => profileService.changePassword(null, "new")],
	])("explains why it could not %s", async (action, run) => {
		authFetch
			.mockResolvedValueOnce(
				new Response('{"detail":"Too weak"}', { status: 400 }),
			)
			.mockResolvedValueOnce(
				new Response("oops", {
					status: 502,
					statusText: "Bad Gateway",
				}),
			);

		await expect(run()).rejects.toThrow("Too weak");
		await expect(run()).rejects.toThrow(
			`Failed to ${action}: Bad Gateway`,
		);
	});

	it("points at the current user's avatar", () => {
		expect(profileService.getAvatarUrl()).toBe("/api/profile/avatar");
	});
});
