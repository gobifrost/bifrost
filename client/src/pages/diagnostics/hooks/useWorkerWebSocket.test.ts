import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { PoolMessage } from "@/services/websocket";
import { useWorkerWebSocket } from "./useWorkerWebSocket";

const socket = vi.hoisted(() => ({
	connected: true,
	listener: undefined as ((connected: boolean) => void) | undefined,
	onMessage: undefined as ((message: PoolMessage) => void) | undefined,
	stopStatus: vi.fn(),
	stopMessages: vi.fn(),
	unsubscribe: vi.fn(),
}));
vi.mock("@/services/websocket", () => ({
	webSocketService: {
		connect: vi.fn().mockResolvedValue(undefined),
		isConnected: () => socket.connected,
		onConnectionStatusChange: (listener: (connected: boolean) => void) => {
			socket.listener = listener;
			return socket.stopStatus;
		},
		onPoolMessage: (onMessage: (message: PoolMessage) => void) => {
			socket.onMessage = onMessage;
			return socket.stopMessages;
		},
		unsubscribe: socket.unsubscribe,
	},
}));

describe("useWorkerWebSocket connection state", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		socket.connected = true;
	});
	it("tracks disconnection and reconnection after the initial subscription and cleans up", async () => {
		const { result, unmount } = renderHook(() => useWorkerWebSocket());
		await waitFor(() => expect(result.current.isConnected).toBe(true));
		act(() => {
			socket.connected = false;
			socket.listener?.(false);
		});
		expect(result.current.isConnected).toBe(false);
		act(() => {
			socket.connected = true;
			socket.listener?.(true);
		});
		expect(result.current.isConnected).toBe(true);
		unmount();
		expect(socket.stopStatus).toHaveBeenCalledOnce();
		expect(socket.stopMessages).toHaveBeenCalledOnce();
		expect(socket.unsubscribe).toHaveBeenCalledWith("platform_workers");
	});
	it("adds and updates pools from heartbeats and drops a pool that goes offline", async () => {
		const { result } = renderHook(() => useWorkerWebSocket());
		await waitFor(() => expect(result.current.isConnected).toBe(true));
		const heartbeat = (workerId: string, memoryMb: number): PoolMessage => ({
			type: "worker_heartbeat",
			worker_id: workerId,
			status: "online",
			processes: [
				{
					process_id: "process-1",
					pid: 7,
					state: "busy",
					memory_mb: memoryMb,
					uptime_seconds: 3,
					executions_completed: 0,
					execution: { execution_id: "run-1", started_at: "", elapsed_seconds: 1 },
				},
			],
		});

		act(() => {
			socket.onMessage?.(heartbeat("worker-1", 10));
			socket.onMessage?.(heartbeat("worker-2", 20));
			socket.onMessage?.(heartbeat("worker-1", 30));
		});
		expect(result.current.pools).toEqual([
			expect.objectContaining({
				worker_id: "worker-1",
				processes: [expect.objectContaining({ memory_mb: 30, current_execution_id: "run-1" })],
			}),
			expect.objectContaining({ worker_id: "worker-2" }),
		]);

		act(() => socket.onMessage?.({ type: "worker_offline", worker_id: "worker-1" }));
		expect(result.current.pools.map((pool) => pool.worker_id)).toEqual(["worker-2"]);
	});
});
