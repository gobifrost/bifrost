import { createElement, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
	get: vi.fn(),
	useMutation: vi.fn(),
	useQuery: vi.fn(),
	connect: vi.fn(),
	unsubscribe: vi.fn(),
	onAgentRunUpdate: vi.fn(),
	onAgentRunStep: vi.fn(),
}));

vi.mock("@/lib/api-client", () => ({
	$api: { useMutation: mocks.useMutation, useQuery: mocks.useQuery },
	apiClient: { GET: mocks.get },
}));
vi.mock("@/services/websocket", () => ({
	webSocketService: {
		connect: mocks.connect,
		unsubscribe: mocks.unsubscribe,
		onAgentRunUpdate: mocks.onAgentRunUpdate,
		onAgentRunStep: mocks.onAgentRunStep,
	},
}));

import { useAgentRunStepStore } from "@/stores/agentRunStepStore";
import {
	useAgentRun,
	useAgentRunListStream,
	useAgentRuns,
	useAgentRunStream,
	useBackfillEligible,
	useBackfillSummaries,
	useCancelBackfillJob,
	useClearVerdict,
	useFlagConversation,
	useInfiniteAgentRuns,
	useMetadataKeys,
	useMetadataValues,
	useRegenerateSummary,
	useRerunAgentRun,
	useSendFlagMessage,
	useSetVerdict,
	useSummaryBackfillJob,
	useSummaryBackfillJobs,
} from "./agentRuns";

let queryClient: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) =>
	createElement(QueryClientProvider, { client: queryClient }, children);

beforeEach(() => {
	vi.resetAllMocks();
	mocks.connect.mockResolvedValue(undefined);
	mocks.onAgentRunUpdate.mockReturnValue(() => undefined);
	mocks.onAgentRunStep.mockReturnValue(() => undefined);
	queryClient = new QueryClient({
		defaultOptions: { queries: { retry: false } },
	});
});

const filters = {
	agentId: "agent-1",
	status: "failed",
	triggerType: "chat",
	orgId: "org-1",
	startDate: "2026-01-01",
	endDate: "2026-01-31",
	q: "printer",
	verdict: "down",
	metadataFilter: '[{"key":"customer","op":"eq","value":"Acme"}]',
};
const filterQuery = {
	agent_id: "agent-1",
	status: "failed",
	trigger_type: "chat",
	org_id: "org-1",
	start_date: "2026-01-01",
	end_date: "2026-01-31",
	q: "printer",
	verdict: "down",
	metadata_filter: '[{"key":"customer","op":"eq","value":"Acme"}]',
};

function requestedQuery(call: number) {
	const url = new URL(mocks.get.mock.calls[call]![0], "http://localhost");
	expect(url.pathname).toBe("/api/agent-runs");
	return Object.fromEntries(url.searchParams);
}

describe("agent run lists", () => {
	it("sends every filter and the page to the list endpoint", async () => {
		mocks.get.mockResolvedValue({ data: { items: [], total: 0 } });

		const { result } = renderHook(
			() => useAgentRuns({ ...filters, limit: 10, offset: 20 }),
			{ wrapper },
		);

		await waitFor(() => expect(result.current.isSuccess).toBe(true));
		expect(requestedQuery(0)).toEqual({
			...filterQuery,
			limit: "10",
			offset: "20",
		});
	});

	it("requests the bare endpoint when there are no filters", async () => {
		mocks.get.mockResolvedValue({ data: { items: [], total: 0 } });

		const { result } = renderHook(() => useAgentRuns(), { wrapper });

		await waitFor(() => expect(result.current.isSuccess).toBe(true));
		expect(mocks.get).toHaveBeenCalledWith("/api/agent-runs", {});
	});

	it("pages with the same filters until every run is loaded", async () => {
		mocks.get
			.mockResolvedValueOnce({
				data: { items: [{ id: "run-1" }, { id: "run-2" }], total: 3 },
			})
			.mockResolvedValueOnce({
				data: { items: [{ id: "run-3" }], total: 3 },
			});

		const { result } = renderHook(
			() => useInfiniteAgentRuns({ ...filters, pageSize: 2 }),
			{ wrapper },
		);
		await waitFor(() => expect(result.current.hasNextPage).toBe(true));
		await act(async () => {
			await result.current.fetchNextPage();
		});

		expect(requestedQuery(0)).toEqual({
			...filterQuery,
			limit: "2",
			offset: "0",
		});
		expect(requestedQuery(1)).toEqual({
			...filterQuery,
			limit: "2",
			offset: "2",
		});
		await waitFor(() => expect(result.current.hasNextPage).toBe(false));
	});

	it("surfaces the API error", async () => {
		const error = { detail: "Not allowed" };
		mocks.get.mockResolvedValue({ error });

		const { result } = renderHook(() => useAgentRuns(), { wrapper });

		await waitFor(() => expect(result.current.error).toBe(error));
	});
});

describe("useAgentRun", () => {
	it("loads one run and waits for an id", async () => {
		mocks.get.mockResolvedValue({ data: { id: "run-1" } });

		const { result, rerender } = renderHook(({ id }) => useAgentRun(id), {
			wrapper,
			initialProps: { id: undefined as string | undefined },
		});
		expect(mocks.get).not.toHaveBeenCalled();
		rerender({ id: "run-1" });

		await waitFor(() =>
			expect(result.current.data).toEqual({ id: "run-1" }),
		);
		expect(mocks.get).toHaveBeenCalledWith("/api/agent-runs/run-1", {});
	});
});

describe("agent run streams", () => {
	const update = {
		run_id: "run-1",
		agent_id: "agent-1",
		agent_name: "Helper",
		trigger_type: "chat",
		status: "completed",
		iterations_used: 2,
		tokens_used: 30,
		duration_ms: 40,
		timestamp: "2026-01-01T00:00:00Z",
	};

	it("patches known runs and prepends new runs in both list caches", async () => {
		const existing = { id: "run-1", status: "running" };
		queryClient.setQueryData(["agent-runs", undefined], {
			items: [existing],
			total: 1,
		});
		queryClient.setQueryData(["agent-runs-infinite", {}], {
			pages: [{ items: [existing], total: 1 }],
			pageParams: [0],
		});
		renderHook(() => useAgentRunListStream(), { wrapper });
		await waitFor(() =>
			expect(mocks.onAgentRunUpdate).toHaveBeenCalledOnce(),
		);
		const listener = mocks.onAgentRunUpdate.mock.calls[0]![0];

		act(() => {
			listener(update);
			listener({ ...update, run_id: "run-2" });
		});

		const list = {
			items: [
				expect.objectContaining({ id: "run-2", status: "completed" }),
				expect.objectContaining({ id: "run-1", status: "completed" }),
			],
			total: 2,
		};
		expect(queryClient.getQueryData(["agent-runs", undefined])).toEqual(
			list,
		);
		expect(queryClient.getQueryData(["agent-runs-infinite", {}])).toEqual({
			pages: [list],
			pageParams: [0],
		});
	});

	it("buffers steps, reports completion, and unsubscribes on unmount", async () => {
		const onComplete = vi.fn();
		const { unmount } = renderHook(
			() => useAgentRunStream("run-1", { onComplete }),
			{ wrapper },
		);
		await waitFor(() =>
			expect(mocks.onAgentRunStep).toHaveBeenCalledOnce(),
		);

		act(() => {
			mocks.onAgentRunStep.mock.calls[0]![1]({
				step: { id: "step-1", step_number: 1 },
				timestamp: "2026-01-01T00:00:00Z",
			});
			mocks.onAgentRunUpdate.mock.calls[0]![0](update);
		});

		expect(
			useAgentRunStepStore.getState().streams["run-1"]?.steps,
		).toEqual([
			expect.objectContaining({
				id: "step-1",
				created_at: "2026-01-01T00:00:00Z",
			}),
		]);
		expect(onComplete).toHaveBeenCalledWith("run-1");
		unmount();
		expect(mocks.unsubscribe).toHaveBeenCalledWith("agent-run:run-1");
	});
});

describe("agent run endpoints", () => {
	it.each([
		[useSetVerdict, "post", "/api/agent-runs/{run_id}/verdict"],
		[useClearVerdict, "delete", "/api/agent-runs/{run_id}/verdict"],
		[useRerunAgentRun, "post", "/api/agent-runs/{run_id}/rerun"],
		[
			useSendFlagMessage,
			"post",
			"/api/agent-runs/{run_id}/flag-conversation/message",
		],
		[
			useRegenerateSummary,
			"post",
			"/api/agent-runs/{run_id}/regenerate-summary",
		],
		[useBackfillSummaries, "post", "/api/agent-runs/backfill-summaries"],
		[
			useCancelBackfillJob,
			"post",
			"/api/agent-runs/backfill-jobs/{job_id}/cancel",
		],
	])("%o uses its mutation endpoint", (hook, method, path) => {
		hook();

		expect(mocks.useMutation).toHaveBeenCalledWith(method, path);
	});

	it.each([
		[
			() => useFlagConversation(undefined),
			"/api/agent-runs/{run_id}/flag-conversation",
			{ path: { run_id: "" } },
		],
		[
			() => useSummaryBackfillJob(undefined),
			"/api/agent-runs/backfill-jobs/{job_id}",
			{ path: { job_id: "" } },
		],
		[
			() => useMetadataKeys(undefined),
			"/api/agent-runs/metadata-keys",
			{ query: { agent_id: "" } },
		],
		[
			() => useMetadataValues("agent-1", undefined),
			"/api/agent-runs/metadata-values",
			{ query: { agent_id: "agent-1", key: "" } },
		],
	])("%o waits for its ids", (hook, path, params) => {
		hook();

		expect(mocks.useQuery).toHaveBeenCalledWith(
			"get",
			path,
			{ params },
			{ enabled: false },
		);
	});

	it("passes the backfill scope through", () => {
		useBackfillEligible("agent-1", "v2", true);
		useSummaryBackfillJobs(true);

		expect(mocks.useQuery).toHaveBeenNthCalledWith(
			1,
			"get",
			"/api/agent-runs/backfill-eligible",
			{
				params: {
					query: {
						agent_id: "agent-1",
						prompt_version_below: "v2",
						include_completed: true,
					},
				},
			},
		);
		expect(mocks.useQuery).toHaveBeenNthCalledWith(
			2,
			"get",
			"/api/agent-runs/backfill-jobs",
			{ params: { query: { active: true } } },
		);
	});
});
