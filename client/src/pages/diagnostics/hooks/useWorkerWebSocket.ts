/**
 * WebSocket hook for real-time pool updates
 *
 * Subscribes to the platform_workers channel and handles:
 * - worker_heartbeat: Full pool state updates
 * - worker_offline: Pool disconnection
 */

import { useEffect, useState, useCallback } from "react";
import { webSocketService, type PoolMessage } from "@/services/websocket";
import type { PoolDetail, ProcessInfo } from "@/services/workers";

interface UseWorkerWebSocketReturn {
	pools: PoolDetail[];
	isConnected: boolean;
}

/**
 * Hook to subscribe to real-time pool updates via WebSocket
 */
export function useWorkerWebSocket(): UseWorkerWebSocketReturn {
	const [pools, setPools] = useState<PoolDetail[]>([]);
	const [isConnected, setIsConnected] = useState(false);

	const handleMessage = useCallback((message: PoolMessage) => {
		switch (message.type) {
			case "worker_heartbeat": {
				// Update or add pool
				setPools((prev) => {
					const idx = prev.findIndex(
						(p) => p.worker_id === message.worker_id,
					);

					// Convert heartbeat processes to ProcessInfo format
					const processes: ProcessInfo[] = (
						message.processes || []
					).map((p) => ({
						process_id: p.process_id,
						pid: p.pid,
						state: p.state,
						current_execution_id: p.execution?.execution_id || null,
						executions_completed: p.executions_completed,
						started_at: null,
						uptime_seconds: p.uptime_seconds,
						memory_mb: p.memory_mb,
						is_alive: true,
						pending_recycle: p.pending_recycle,
					}));

					const updatedPool: PoolDetail = {
						worker_id: message.worker_id,
						hostname: message.hostname || null,
						status: message.status || null,
						started_at: message.started_at || null,
						last_heartbeat: message.timestamp || null,
						processes,
						requirements_installed:
							message.requirements_installed ?? null,
						requirements_total: message.requirements_total ?? null,
						memory_current_bytes:
							message.memory_current_bytes ?? -1,
						memory_max_bytes: message.memory_max_bytes ?? -1,
					};

					if (idx >= 0) {
						const updated = [...prev];
						updated[idx] = updatedPool;
						return updated;
					}
					return [...prev, updatedPool];
				});
				break;
			}

			case "worker_offline": {
				// Remove pool
				setPools((prev) =>
					prev.filter((p) => p.worker_id !== message.worker_id),
				);
				break;
			}
		}
	}, []);

	useEffect(() => {
		let mounted = true;
		const unsubscribeConnection = webSocketService.onConnectionStatusChange(
			(connected) => {
				if (mounted) setIsConnected(connected);
			},
		);
		let unsubscribePoolMessages: (() => void) | null = null;

		const connect = async () => {
			try {
				// Subscribe to platform workers channel
				await webSocketService.connect(["platform_workers"]);

				if (!mounted) return;

				if (webSocketService.isConnected()) {
					setIsConnected(true);
				}

				// Register callback for pool messages
				unsubscribePoolMessages =
					webSocketService.onPoolMessage(handleMessage);
			} catch (error) {
				console.error("[useWorkerWebSocket] Failed to connect:", error);
				if (mounted) {
					setIsConnected(false);
				}
			}
		};

		void connect();

		return () => {
			mounted = false;
			unsubscribeConnection();
			if (unsubscribePoolMessages) {
				unsubscribePoolMessages();
			}
			void webSocketService.unsubscribe("platform_workers");
		};
	}, [handleMessage]);

	return { pools, isConnected };
}
