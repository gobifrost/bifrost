import { beforeEach, describe, expect, it, vi } from "vitest";

const { get } = vi.hoisted(() => ({ get: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ apiClient: { GET: get } }));

import { getTools } from "./tools";

beforeEach(() => get.mockReset());

describe("getTools", () => {
	it("asks for deactivated tools only when requested", async () => {
		const data = { tools: [{ id: "tool-1", type: "system" }] };
		get.mockResolvedValue({ data });

		await expect(getTools(true)).resolves.toBe(data);
		await expect(getTools()).resolves.toBe(data);

		expect(get.mock.calls).toEqual([
			["/api/tools", { params: { query: { include_inactive: true } } }],
			["/api/tools", { params: { query: {} } }],
		]);
	});

	it("reports a failed request", async () => {
		get.mockResolvedValue({ error: { detail: "boom" } });

		await expect(getTools()).rejects.toThrow("Failed to fetch tools");
	});
});
