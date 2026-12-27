import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { useChatPresentation } from "./useChatPresentation";

const harness = vi.hoisted(() => ({
	queryClient: { invalidateQueries: vi.fn() },
	request: vi.fn(),
	subscribe: vi.fn(),
	unsubscribe: vi.fn(),
	cancel: vi.fn(),
	snapshot: vi.fn(),
}));
vi.mock("@tanstack/react-query", () => ({
	useQueryClient: () => harness.queryClient,
}));
vi.mock("@/lib/api-client", () => ({ apiClient: { POST: harness.request } }));
vi.mock("@/services/platformJobs", async (importOriginal) => ({
	...(await importOriginal<typeof import("@/services/platformJobs")>()),
	observePlatformJob: harness.snapshot,
}));
vi.mock("@/services/websocket", () => ({
	webSocketService: { onPlatformJobUpdate: harness.subscribe },
}));

beforeEach(() => {
	vi.clearAllMocks();
	harness.request.mockResolvedValue({ data: { job_id: "job" } });
	harness.subscribe.mockReturnValue(harness.unsubscribe);
	harness.snapshot.mockReturnValue({
		promise: Promise.resolve(),
		cancel: harness.cancel,
	});
});

it("fills an incomplete open chat once and refreshes the title and recents on completion", async () => {
	const { rerender } = renderHook(
		({ id }: { id?: string }) => useChatPresentation(id),
		{
			initialProps: { id: undefined } as { id?: string },
		},
	);
	await act(async () => {});
	expect(harness.request).not.toHaveBeenCalled();
	rerender({ id: "old-chat" });
	await waitFor(() => expect(harness.subscribe).toHaveBeenCalledTimes(1));
	rerender({ id: "old-chat" });
	expect(harness.request).toHaveBeenCalledTimes(1);
	const update = harness.subscribe.mock.calls[0][1];
	update({ status: "running" });
	expect(harness.queryClient.invalidateQueries).not.toHaveBeenCalled();
	update({ status: "succeeded" });
	update({ status: "succeeded" });
	expect(harness.queryClient.invalidateQueries).toHaveBeenCalledTimes(2);
	expect(harness.unsubscribe).toHaveBeenCalledTimes(1);
	expect(harness.cancel).toHaveBeenCalledTimes(1);
});

it("disposes the job observer when leaving a conversation", async () => {
	const { unmount } = renderHook(() => useChatPresentation("id"));
	await waitFor(() => expect(harness.snapshot).toHaveBeenCalledTimes(1));
	unmount();
	expect(harness.unsubscribe).toHaveBeenCalledTimes(1);
	expect(harness.cancel).toHaveBeenCalledTimes(1);
	harness.subscribe.mock.calls[0][1]({ status: "succeeded" });
	expect(harness.queryClient.invalidateQueries).not.toHaveBeenCalled();
});
