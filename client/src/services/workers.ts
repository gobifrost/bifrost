/**
 * Workers API service
 *
 * Provides hooks for:
 * - Listing process pools and their status
 * - Recycling every process in a pool
 * - Queue status
 * - Worker metrics
 */

import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { authFetch } from "@/lib/api-client";
import type { components } from "@/lib/v1";

// =============================================================================
// Types
// =============================================================================

// Process states from ProcessPoolManager: idle, busy, killed
type ProcessState = "idle" | "busy" | "killed";

export interface ProcessInfo {
	process_id: string;
	pid: number;
	state: ProcessState;
	current_execution_id: string | null;
	executions_completed: number;
	started_at: string | null;
	uptime_seconds: number;
	memory_mb: number;
	is_alive: boolean;
	pending_recycle?: boolean;
}

export interface PoolSummary {
	worker_id: string;
	hostname: string | null;
	status: string | null;
	started_at: string | null;
	pool_size: number;
	idle_count: number;
	busy_count: number;
	last_heartbeat: string | null;
	requirements_installed: number | null;
	requirements_total: number | null;
}

export interface PoolDetail {
	worker_id: string;
	hostname: string | null;
	status: string | null;
	started_at: string | null;
	last_heartbeat: string | null;
	processes: ProcessInfo[];
	requirements_installed: number | null;
	requirements_total: number | null;
	memory_current_bytes?: number;
	memory_max_bytes?: number;
}

export interface PoolsListResponse {
	pools: PoolSummary[];
	total: number;
}

export interface QueueItem {
	execution_id: string;
	position: number;
	queued_at: string | null;
}

export interface QueueStatusResponse {
	total: number;
	items: QueueItem[];
}

export type RecycleAllResponse = components["schemas"]["RecycleAllResponse"];

// =============================================================================
// Pool Hooks
// =============================================================================

/**
 * Hook to fetch all process pools
 */
export function usePools() {
	return useQuery<PoolsListResponse>({
		queryKey: ["pools"],
		queryFn: async () => {
			const response = await authFetch("/api/platform/workers");
			if (!response.ok) {
				throw new Error(`Failed to fetch pools: ${response.statusText}`);
			}
			return response.json();
		},
		// No polling - real-time updates come via WebSocket (useWorkerWebSocket)
	});
}

// =============================================================================
// Queue Hooks
// =============================================================================

/**
 * Hook to fetch queue status
 */
export function useQueueStatus(params?: { limit?: number; offset?: number }) {
	return useQuery<QueueStatusResponse>({
		queryKey: ["queue", params],
		queryFn: async () => {
			const searchParams = new URLSearchParams();
			if (params?.limit) searchParams.set("limit", String(params.limit));
			if (params?.offset) searchParams.set("offset", String(params.offset));

			const url = `/api/platform/queue${searchParams.toString() ? `?${searchParams}` : ""}`;
			const response = await authFetch(url);
			if (!response.ok) {
				throw new Error(`Failed to fetch queue: ${response.statusText}`);
			}
			return response.json();
		},
		// No polling - real-time updates come via WebSocket (useWorkerWebSocket)
	});
}

/**
 * Hook to recycle all processes in a pool
 */
export function useRecycleAllProcesses() {
	const queryClient = useQueryClient();

	return useMutation<
		RecycleAllResponse,
		Error,
		{ workerId: string; reason?: string }
	>({
		mutationFn: async ({ workerId, reason }) => {
			const response = await authFetch(
				`/api/platform/workers/${workerId}/recycle-all`,
				{
					method: "POST",
					body: JSON.stringify({ reason }),
				}
			);
			if (!response.ok) {
				const error = await response.json().catch(() => ({}));
				throw new Error(
					error.detail || `Failed to recycle: ${response.statusText}`
				);
			}
			return response.json();
		},
		onSuccess: () => {
			queryClient.invalidateQueries({ queryKey: ["pools"] });
		},
	});
}

// =============================================================================
// Worker Metrics (Time-Series for Diagnostics Chart)
// =============================================================================

export type WorkerMetricPoint = components["schemas"]["WorkerMetricPoint"];
export type WorkerMetricsResponse = components["schemas"]["WorkerMetricsResponse"];

export function useWorkerMetrics(range: string = "1h") {
    return useQuery<WorkerMetricsResponse>({
        queryKey: ["worker-metrics", range],
        queryFn: async () => {
            const response = await authFetch(
                `/api/platform/workers/metrics?range=${range}`
            );
            if (!response.ok) {
                throw new Error(
                    `Failed to fetch worker metrics: ${response.statusText}`
                );
            }
            return response.json();
        },
        refetchInterval: 60_000, // Refresh every 60s to get new data points
    });
}
