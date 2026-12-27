import { createElement, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { authFetch } from "@/lib/api-client";
import {
	usePools,
	useQueueStatus,
	useRecycleAllProcesses,
	useWorkerMetrics,
	type WorkerMetricsResponse,
} from "./workers";

vi.mock("@/lib/api-client", () => ({ authFetch: vi.fn() }));

it("retains exact time buckets and unknown memory values from the metrics endpoint", async () => {
	const payload: WorkerMetricsResponse = {
		range: "7d",
		points: [
			{
				group: "Nov 10",
				bucket_start: "2026-11-10T01:30:00Z",
				worker_id: "a",
				memory_current: -1,
				memory_max: 4096,
				fork_count: 0,
				busy_count: 0,
				idle_count: 0,
			},
		],
	};
	vi.mocked(authFetch).mockResolvedValue(
		new Response(JSON.stringify(payload)),
	);
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false } },
	});
	const wrapper = ({ children }: { children: ReactNode }) =>
		createElement(QueryClientProvider, { client }, children);
	const { result, unmount } = renderHook(() => useWorkerMetrics("7d"), {
		wrapper,
	});
	await waitFor(() => expect(result.current.isSuccess).toBe(true));
	expect(authFetch).toHaveBeenCalledWith(
		"/api/platform/workers/metrics?range=7d",
	);
	expect(result.current.data).toEqual(payload);
	unmount();
	client.clear();
});

describe("worker pools and queue", () => {
	let client: QueryClient;
	const wrapper = ({ children }: { children: ReactNode }) =>
		createElement(QueryClientProvider, { client }, children);

	beforeEach(() => {
		vi.mocked(authFetch).mockReset();
		client = new QueryClient({
			defaultOptions: { queries: { retry: false } },
		});
	});

	it("loads pools and one page of the queue", async () => {
		vi.mocked(authFetch).mockImplementation(async (url) =>
			Response.json(
				url === "/api/platform/workers"
					? { pools: [], total: 0 }
					: { items: [], total: 0 },
			),
		);

		const { result } = renderHook(
			() => ({
				pools: usePools(),
				queue: useQueueStatus({ limit: 10, offset: 20 }),
			}),
			{ wrapper },
		);

		await waitFor(() => expect(result.current.queue.isSuccess).toBe(true));
		await waitFor(() => expect(result.current.pools.isSuccess).toBe(true));
		expect(result.current.pools.data).toEqual({ pools: [], total: 0 });
		expect(authFetch).toHaveBeenCalledWith(
			"/api/platform/queue?limit=10&offset=20",
		);
	});

	it("recycles a whole pool, then refreshes the pools", async () => {
		const response = { success: true, processes_affected: 3 };
		vi.mocked(authFetch)
			.mockResolvedValueOnce(Response.json(response))
			.mockResolvedValueOnce(
				Response.json({ detail: "Pool is offline" }, { status: 409 }),
			);
		const invalidate = vi.spyOn(client, "invalidateQueries");
		const { result } = renderHook(() => useRecycleAllProcesses(), {
			wrapper,
		});

		await expect(
			result.current.mutateAsync({ workerId: "worker-1", reason: "test" }),
		).resolves.toEqual(response);
		expect(authFetch).toHaveBeenCalledWith(
			"/api/platform/workers/worker-1/recycle-all",
			{ method: "POST", body: JSON.stringify({ reason: "test" }) },
		);
		expect(invalidate).toHaveBeenCalledWith({ queryKey: ["pools"] });
		await expect(
			result.current.mutateAsync({ workerId: "worker-1" }),
		).rejects.toThrow("Pool is offline");
	});
});
