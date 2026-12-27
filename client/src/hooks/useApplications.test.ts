import { beforeEach, describe, expect, it, vi } from "vitest";

const mockPost = vi.fn();

vi.mock("@/lib/api-client", () => ({
	$api: {},
	apiClient: {
		POST: (...args: unknown[]) => mockPost(...args),
	},
}));

import { batchUpdateApplicationSdks } from "./useApplications";

beforeEach(() => {
	mockPost.mockReset();
});

describe("application SDK update enqueue", () => {
	it("queues selected app SDK updates in one batch request", async () => {
		const response = {
			accepted: [],
			skipped: [{ application_id: "app-2", reason: "current" }],
		};
		mockPost.mockResolvedValue({ data: response });

		const result = await batchUpdateApplicationSdks(["app-1", "app-2"]);

		expect(mockPost).toHaveBeenCalledOnce();
		expect(mockPost).toHaveBeenCalledWith("/api/applications/sdk/update", {
			body: { application_ids: ["app-1", "app-2"] },
		});
		expect(result).toEqual(response);
	});
});
