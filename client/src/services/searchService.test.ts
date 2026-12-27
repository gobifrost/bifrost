import { beforeEach, describe, expect, it, vi } from "vitest";

const { post } = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ apiClient: { POST: post } }));

import { searchService, type SearchRequest } from "./searchService";

const request = { query: "needle" } as SearchRequest;

beforeEach(() => post.mockReset());

describe("searchService", () => {
	it("returns the matching files", async () => {
		const data = { files: [], next_cursor: null };
		post.mockResolvedValue({ data });

		await expect(searchService.searchFiles(request)).resolves.toBe(data);
		expect(post).toHaveBeenCalledWith("/api/files/search", {
			body: request,
		});
	});

	it("shows the server's reason, or its own message", async () => {
		post.mockResolvedValueOnce({
			error: { detail: "Bad pattern" },
		}).mockResolvedValueOnce({ error: {} });

		await expect(searchService.searchFiles(request)).rejects.toThrow(
			"Bad pattern",
		);
		await expect(searchService.searchFiles(request)).rejects.toThrow(
			"Failed to search files",
		);
	});
});
