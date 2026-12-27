import { beforeEach, describe, expect, it, vi } from "vitest";

const { authFetch } = vi.hoisted(() => ({ authFetch: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ authFetch }));

import { dismissNotification, getNotifications } from "./notifications";

beforeEach(() => authFetch.mockReset());

describe("notifications service", () => {
	it("converts API notifications to the store's shape", async () => {
		const shared = {
			id: "notification-1",
			category: "file_upload",
			title: "Uploading",
			description: null,
			status: "running",
			percent: 40,
			error: null,
			result: null,
			metadata: { files: 2 },
		};
		authFetch.mockResolvedValue(
			new Response(
				JSON.stringify({
					notifications: [
						{
							...shared,
							created_at: "2026-01-01T00:00:00Z",
							updated_at: "2026-01-01T00:01:00Z",
							user_id: "user-1",
						},
					],
				}),
			),
		);

		await expect(getNotifications()).resolves.toEqual([
			{
				...shared,
				createdAt: "2026-01-01T00:00:00Z",
				updatedAt: "2026-01-01T00:01:00Z",
				userId: "user-1",
			},
		]);
		expect(authFetch).toHaveBeenCalledWith("/api/notifications");
	});

	it("reports a failed list request", async () => {
		authFetch.mockResolvedValue(new Response(null, { status: 500 }));

		await expect(getNotifications()).rejects.toThrow(
			"Failed to fetch notifications: 500",
		);
	});

	it("treats an already dismissed notification as dismissed", async () => {
		authFetch.mockResolvedValue(new Response(null, { status: 404 }));

		await expect(
			dismissNotification("notification-1"),
		).resolves.toBeUndefined();
		expect(authFetch).toHaveBeenCalledWith(
			"/api/notifications/notification-1",
			{ method: "DELETE" },
		);
	});

	it("reports any other dismiss failure", async () => {
		authFetch.mockResolvedValue(new Response(null, { status: 500 }));

		await expect(dismissNotification("notification-1")).rejects.toThrow(
			"Failed to dismiss notification: 500",
		);
	});
});
