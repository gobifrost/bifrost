/**
 * WebSocket Service for real-time execution updates
 *
 * Provides connection management and event subscriptions for:
 * - Execution status updates (for execution details screen)
 * - Execution log messages
 * - User notifications
 */

import type { components } from "@/lib/v1";
import { refreshAccessToken } from "@/lib/api-client";
import { getActiveToken, getFrameSessionId, isAppFrame } from "@/lib/auth-token";
import type { ChatStreamEnvelope } from "@/lib/chat-runtime";
import { useNotificationStore } from "@/stores/notificationStore";
import type { Notification } from "@/stores/notificationStore";

// Wait reasons for pending executions
export type WaitReason = "queued" | "memory_pressure";

// File activity events from CLI push/watch
export interface FileActivityEvent {
	type: "file_push" | "watch_start" | "watch_stop";
	user_id: string;
	user_name: string;
	prefix: string;
	file_count: number;
	is_watch: boolean;
	timestamp: string;
}

// One esbuild error/warning, with location info so the UI can link to the file.
export interface BundleMessage {
	text: string;
	file: string | null;
	line: number | null;
	column: number | null;
	line_text: string | null;
}

// Code engine file update (includes full content for real-time preview)
export interface AppCodeFileUpdate {
	type: "app_code_file_update";
	appId: string;
	action: "create" | "update" | "delete";
	path: string;
	source: string | null;
	compiled: string | null;
	// Present after a successful bundle rebuild. Signals clients to reload
	// the bundle entry (URL changes because the hash changes).
	bundle: {
		entry: string;
		css: string | null;
		duration_ms: number;
	} | null;
	// Present when the bundle rebuild failed. The UI shows this as a
	// dismissible banner over the still-rendered last-good bundle.
	error: {
		messages: BundleMessage[];
	} | null;
	userId: string;
	userName: string;
	timestamp: string;
}

export interface AppPublishedUpdate {
	type: "app_published";
	appId: string;
	newVersionId: string;
	userId: string;
	userName: string;
	timestamp: string;
}

export type PlatformJobUpdate = components["schemas"]["PlatformJobPublic"];

// Frontend-specific WebSocket event types (wrappers around backend messages)
interface ExecutionUpdate {
	executionId: string;
	status: string;
	isComplete: boolean;
	// Queue visibility fields
	queuePosition?: number;
	waitReason?: WaitReason;
	availableMemoryMb?: number;
	requiredMemoryMb?: number;
}

/** Queue metadata that does not change the execution's authoritative status. */
interface ExecutionQueueUpdate {
	executionId: string;
	queuePosition: number;
	waitReason: WaitReason;
}

// Frontend wrapper with execution context
// Note: id and sequence are optional for WebSocket logs (not yet persisted)
// but required in API responses (persisted logs have database IDs)
export interface ExecutionLog {
	executionId: string;
	id?: number; // Only present for persisted logs from API
	timestamp: string;
	level: string;
	message: string;
	data?: Record<string, unknown> | null;
	sequence?: number; // Only present when sequencing is enabled
}

/** Live service log line (bridged from the attempt stream, snake_case). */
export interface ServiceLog {
	serviceId: string;
	attemptId: string;
	timestamp: string;
	level: string;
	message: string;
}

interface NewExecution {
	execution_id: string;
	workflow_name: string;
	executed_by: string;
	executed_by_name: string;
	status: string;
	started_at: string | null;
	timestamp: string;
}

export interface HistoryUpdate {
	execution_id: string;
	workflow_name: string;
	status: string;
	executed_by: string;
	executed_by_name: string;
	org_id?: string;
	started_at: string;
	completed_at?: string;
	duration_ms?: number;
	timestamp: string;
}

export interface PackageProgress {
	action: "install" | "uninstall";
	line: string;
	total: number;
	installing: number;
	// FOLDED count: workers past the install step (installed + recycling +
	// recycled). recycling/recycled below are raw — don't sum installed with
	// them or you'll double-count.
	installed: number;
	recycling: number;
	recycled: number;
	failed: number;
	failures: {
		worker: string;
		package: string | null;
		error: string | null;
	}[];
}

// Event source update types for real-time event streaming
interface EventSourceEvent {
	id: string;
	event_source_id: string;
	event_type: string | null;
	status: string;
	received_at: string | null;
	source_ip: string | null;
	success_count: number;
	failed_count: number;
	delivery_count: number;
}

export interface EventSourceUpdate {
	type: "event_created" | "event_updated";
	event: EventSourceEvent;
}

// Agent run update types for real-time streaming
export interface AgentRunUpdate {
	type: "agent_run_update";
	run_id: string;
	agent_id: string | null;
	agent_name: string;
	status: string;
	trigger_type: string;
	iterations_used: number;
	tokens_used: number;
	duration_ms: number | null;
	error: string | null;
	org_id: string | null;
	started_at: string | null;
	completed_at: string | null;
	summary_status: string | null;
	summary_error: string | null;
	asked: string | null;
	did: string | null;
	confidence: number | null;
	timestamp: string;
}

interface SummaryBackfillUpdate {
	type: "summary_backfill_update";
	job_id: string;
	total: number;
	succeeded: number;
	failed: number;
	status: string;
	estimated_cost_usd: string;
	actual_cost_usd: string;
	timestamp: string;
}

export interface AgentRunStepUpdate {
	type: "agent_run_step";
	run_id: string;
	step: {
		id: string;
		run_id: string;
		step_number: number;
		type: string;
		content: Record<string, unknown> | null;
		tokens_used: number | null;
		duration_ms: number | null;
	};
	timestamp: string;
}

// Chat event payloads are generated from the backend contract. The socket only
// transports the versioned ChatStreamEnvelope below; it never executes a turn.
export type ChatToolProgress = components["schemas"]["ToolProgress"];
export type ChatStreamChunk = components["schemas"]["ChatStreamChunk"];

// TodoItem type for todo list updates from SDK
export interface TodoItem {
	content: string;
	status: "pending" | "in_progress" | "completed";
	active_form: string;
}

// Pool/worker message types for real-time diagnostics
interface PoolHeartbeatMessage {
	type: "worker_heartbeat";
	worker_id: string;
	hostname?: string;
	status?: string;
	started_at?: string;
	timestamp?: string;
	pool_size?: number;
	idle_count?: number;
	busy_count?: number;
	requirements_installed?: number;
	requirements_total?: number;
	memory_current_bytes?: number;
	memory_max_bytes?: number;
	processes?: Array<{
		process_id: string;
		pid: number;
		state: "idle" | "busy" | "killed";
		memory_mb: number;
		uptime_seconds: number;
		executions_completed: number;
		pending_recycle?: boolean;
		execution?: {
			execution_id: string;
			started_at: string;
			elapsed_seconds: number;
		};
	}>;
}

interface PoolOfflineMessage {
	type: "worker_offline";
	worker_id: string;
}

export type PoolMessage = PoolHeartbeatMessage | PoolOfflineMessage;

// Message types from backend
type WebSocketMessage =
	| { type: "connected"; channels: string[]; userId: string }
	| { type: "subscribed"; channel: string }
	| { type: "unsubscribed"; channel: string }
	| { type: "pong" }
	| { type: "execution_update"; executionId: string; [key: string]: unknown }
	| ({ type: "execution_queue_update" } & ExecutionQueueUpdate)
	| { type: "execution_log"; executionId: string; [key: string]: unknown }
	| { type: "service_log"; service_id: string; [key: string]: unknown }
	| { type: "history_update"; [key: string]: unknown }
	| { type: "notification_created"; notification: NotificationPayload }
	| { type: "notification_updated"; notification: NotificationPayload }
	| { type: "notification_dismissed"; notification_id: string }
	| { type: "platform_job_updated"; job: PlatformJobUpdate }
	| ({ type: "progress" } & PackageProgress)
	| EventSourceUpdate
	| ({ type: "chat_run_event" } & ChatStreamEnvelope)
	| AppCodeFileUpdate
	| AppPublishedUpdate
	| PoolMessage
	| FileActivityEvent
	| AgentRunUpdate
	| AgentRunStepUpdate
	| SummaryBackfillUpdate;

type NotificationPayload = components["schemas"]["NotificationPublic"];

type ExecutionUpdateCallback = (update: ExecutionUpdate) => void;
type ExecutionQueueUpdateCallback = (update: ExecutionQueueUpdate) => void;
type ExecutionLogCallback = (log: ExecutionLog) => void;
type ServiceLogCallback = (log: ServiceLog) => void;
type NewExecutionCallback = (execution: NewExecution) => void;
type HistoryUpdateCallback = (update: HistoryUpdate) => void;
type PackageProgressCallback = (p: PackageProgress) => void;
type EventSourceUpdateCallback = (update: EventSourceUpdate) => void;
type ChatStreamCallback = (event: ChatStreamEnvelope) => void;
type AppCodeFileUpdateCallback = (update: AppCodeFileUpdate) => void;
type AppPublishedUpdateCallback = (update: AppPublishedUpdate) => void;
type PlatformJobUpdateCallback = (update: PlatformJobUpdate) => void;
type PoolMessageCallback = (message: PoolMessage) => void;
type FileActivityCallback = (event: FileActivityEvent) => void;
type AgentRunUpdateCallback = (update: AgentRunUpdate) => void;
type SummaryBackfillUpdateCallback = (update: SummaryBackfillUpdate) => void;
type AgentRunStepCallback = (update: AgentRunStepUpdate) => void;

/**
 * Check if a JWT token is an embed token by inspecting its claims.
 */
function isEmbedToken(token: string): boolean {
	try {
		const parts = token.split(".");
		if (parts.length !== 3) return false;
		const payload = JSON.parse(atob(parts[1]));
		return payload.embed === true;
	} catch {
		return false;
	}
}

// Client routing only: the server still authenticates every frame. A refresh
// keeps the durable SID, while another login/family must get its own socket.
function socketSessionKey(token: string | null): string | null {
	if (!token) return null;
	try {
		const payload = JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
		if (typeof payload.sub === "string" && typeof payload.sid === "string") {
			return JSON.stringify([payload.sub, payload.sid]);
		}
		return null;
	} catch {
		return null;
	}
}

/** Register a callback under a key. The returned function removes it again. */
function addKeyedCallback<T>(
	registry: Map<string, Set<T>>,
	key: string,
	callback: T,
): () => void {
	const callbacks = registry.get(key) ?? new Set<T>();
	callbacks.add(callback);
	registry.set(key, callbacks);
	return () => {
		registry.get(key)?.delete(callback);
		if (registry.get(key)?.size === 0) registry.delete(key);
	};
}

class WebSocketService {
	private ws: WebSocket | null = null;
	private connectionSessionKey: string | null = null;
	private connectionGeneration = 0;
	private connectionPromise: Promise<void> | null = null;
	private isConnecting = false;
	private retryCount = 0;
	private reconnectTimeout: ReturnType<typeof setTimeout> | null = null;
	private pingInterval: ReturnType<typeof setInterval> | null = null;

	// Subscribers for different event types
	private executionUpdateCallbacks = new Map<
		string,
		Set<ExecutionUpdateCallback>
	>();
	private executionQueueUpdateCallbacks = new Map<
		string,
		Set<ExecutionQueueUpdateCallback>
	>();
	private executionLogCallbacks = new Map<
		string,
		Set<ExecutionLogCallback>
	>();
	private serviceLogCallbacks = new Map<string, Set<ServiceLogCallback>>();
	private newExecutionCallbacks = new Set<NewExecutionCallback>();
	private historyUpdateCallbacks = new Set<HistoryUpdateCallback>();
	private packageProgressCallbacks = new Set<PackageProgressCallback>();
	private eventSourceUpdateCallbacks = new Map<
		string,
		Set<EventSourceUpdateCallback>
	>();
	private chatStreamCallbacks = new Map<string, ChatStreamCallback>();
	private appCodeFileUpdateCallbacks = new Map<
		string,
		Set<AppCodeFileUpdateCallback>
	>();
	private appPublishedUpdateCallbacks = new Map<
		string,
		Set<AppPublishedUpdateCallback>
	>();
	private platformJobUpdateCallbacks = new Map<
		string,
		Set<PlatformJobUpdateCallback>
	>();
	private allPlatformJobUpdateCallbacks =
		new Set<PlatformJobUpdateCallback>();
	private poolMessageCallbacks = new Set<PoolMessageCallback>();
	private fileActivityCallbacks = new Set<FileActivityCallback>();
	private agentRunUpdateCallbacks: Set<AgentRunUpdateCallback> = new Set();
	private summaryBackfillCallbacks: Map<
		string,
		Set<SummaryBackfillUpdateCallback>
	> = new Map();
	private agentRunStepCallbacks: Map<string, Set<AgentRunStepCallback>> =
		new Map();
	private connectionStatusCallbacks = new Set<(connected: boolean) => void>();

	// Track the server's acknowledged channels separately from the channels
	// callers currently want. A delayed unsubscribe acknowledgement must not
	// erase a channel that has since been requested again.
	private subscribedChannels = new Set<string>();
	private desiredChannels = new Set<string>();
	private pendingSubscriptions = new Set<string>();

	/** Request advisory live updates; the shared transport owns failure reporting. */
	connectInBackground(channels: string[] = []): void {
		void this.connect(channels).catch((error: unknown) => {
			console.error("[WebSocket] Background connection failed:", error);
		});
	}

	/**
	 * Connect to WebSocket with authentication
	 */
	async connect(channels: string[] = []): Promise<void> {
		const sessionKey = socketSessionKey(getActiveToken());
		if (this.connectionSessionKey !== sessionKey && (this.ws || this.isConnecting || this.connectionSessionKey !== null)) {
			await this.disconnect();
		}
		this.connectionSessionKey = sessionKey;
		channels.forEach((channel) => this.desiredChannels.add(channel));

		// If already connected, just subscribe to new channels
		if (this.ws?.readyState === WebSocket.OPEN) {
			this.reconcileChannels(channels);
			return;
		}

		// If already connecting, wait for that connection
		if (this.isConnecting && this.connectionPromise) {
			const generation = this.connectionGeneration;
			await this.connectionPromise;
			if (this.connectionGeneration === generation) this.reconcileChannels(channels);
			return;
		}

		this.isConnecting = true;
		const generation = this.connectionGeneration;
		const pending = this._connect(Array.from(this.desiredChannels));
		this.connectionPromise = pending;
		try {
			await pending;
			if (this.connectionGeneration === generation) this.reconcileChannels(channels);
		} finally {
			if (this.connectionGeneration === generation) {
				this.isConnecting = false;
				this.connectionPromise = null;
			}
		}
	}

	private async _connect(channels: string[]): Promise<void> {
		let socket: WebSocket | null = null;
		const generation = this.connectionGeneration;
		try {
			channels.forEach((channel) => this.pendingSubscriptions.add(channel));

			// Build WebSocket URL with channels
			const protocol =
				window.location.protocol === "https:" ? "wss:" : "ws:";
			const host = window.location.host;

			// Add channels as query params
			const params = new URLSearchParams();
			channels.forEach((ch) => params.append("channels", ch));

			// Embed tokens need a query parameter because the browser WebSocket API
			// cannot set custom authorization headers. Browser impersonation uses
			// its HttpOnly marker cookie, so its bearer never enters the URL.
			const activeToken = getActiveToken();
			if (isAppFrame()) {
				const frameSession = getFrameSessionId();
				if (!frameSession) throw new Error("App frame session required");
				params.set("frame", frameSession);
			} else if (activeToken && isEmbedToken(activeToken)) {
				params.set("token", activeToken);
			}

			const wsUrl = `${protocol}//${host}/ws/connect?${params.toString()}`;

			// Create WebSocket connection
			// Note: Cookies (including access_token) are automatically sent by the browser
			socket = new WebSocket(wsUrl);
			this.ws = socket;

			// Set up WebSocket handlers
			this.ws.onopen = () => {
				if (this.ws !== socket) return;
				this.retryCount = 0;
				this.startPingInterval();
				this.connectionStatusCallbacks.forEach((cb) => cb(true));
			};

			this.ws.onmessage = (event) => {
				if (this.ws !== socket) return;
				try {
					const message = JSON.parse(event.data) as WebSocketMessage;
					this.handleMessage(message);
				} catch (error) {
					console.error(
						"[WebSocket] Failed to parse message:",
						error,
					);
				}
			};

			this.ws.onerror = (error) => {
				if (this.ws !== socket) return;
				console.error("[WebSocket] Error:", error);
			};

			this.ws.onclose = (event) => {
				if (this.ws !== socket) return;
				this.ws = null;
				this.subscribedChannels.clear();
				this.pendingSubscriptions.clear();
				this.stopPingInterval();
				this.connectionStatusCallbacks.forEach((cb) => cb(false));

				// Attempt to reconnect if not a normal closure
				if (event.code !== 1000) {
					this.retryCount++;
					const delay = Math.min(
						1000 * Math.pow(2, this.retryCount),
						30000,
					);
					this.reconnectTimeout = setTimeout(async () => {
						// If unauthorized (4001), refresh token before reconnecting
						// Browser will send fresh cookie on next WebSocket handshake
						if (event.code === 4001) {
							console.warn(
								"[WebSocket] Token expired, refreshing before reconnect",
							);
							const refreshed = await refreshAccessToken();
							if (!refreshed) return;
						}
						this.connectInBackground(Array.from(this.desiredChannels));
					}, delay);
				}
			};

			// Wait for connection to open
			await new Promise<void>((resolve, reject) => {
				const timeout = setTimeout(() => {
					reject(new Error("WebSocket connection timeout"));
				}, 10000);

				if (this.ws) {
					this.ws.addEventListener(
						"open",
						() => {
							clearTimeout(timeout);
							resolve();
						},
						{ once: true },
					);
					this.ws.addEventListener("close", () => {
						clearTimeout(timeout);
						reject(new Error("WebSocket closed before connection completed"));
					}, { once: true });
					this.ws.addEventListener(
						"error",
						(error) => {
							clearTimeout(timeout);
							reject(error);
						},
						{ once: true },
					);
				}
			});
		} catch (error) {
			// Explicit disconnect/session replacement cancels the old attempt.
			if (this.connectionGeneration !== generation) return;
			this.ws = null;
			throw error;
		}
	}

	/**
	 * Handle incoming WebSocket messages
	 */
	private handleMessage(message: WebSocketMessage) {
		switch (message.type) {
			case "connected":
				message.channels.forEach((channel) => {
					const wasPending = this.pendingSubscriptions.has(channel);
					this.subscribedChannels.add(channel);
					this.pendingSubscriptions.delete(channel);
					// The server may include implicit channels (such as user:<id>)
					// that the client did not request. Leave those intact.
					if (wasPending || this.desiredChannels.has(channel)) {
						this.reconcileChannel(channel);
					}
				});
				this.reconcileChannels(this.desiredChannels);
				break;

			case "subscribed":
				this.subscribedChannels.add(message.channel);
				this.pendingSubscriptions.delete(message.channel);
				this.reconcileChannel(message.channel);
				break;

			case "unsubscribed":
				this.subscribedChannels.delete(message.channel);
				if (this.desiredChannels.has(message.channel)) {
					void this.subscribe(message.channel);
				}
				break;

			case "pong":
				// Heartbeat response
				break;

			case "execution_update":
				this.dispatchExecutionUpdate(message);
				break;

			case "execution_queue_update":
				this.dispatchExecutionQueueUpdate(message);
				break;

			case "execution_log":
				this.dispatchExecutionLog(message);
				break;

			case "service_log":
				this.dispatchServiceLog(message);
				break;

			case "history_update":
				this.dispatchHistoryUpdate(message);
				break;

			case "notification_created":
			case "notification_updated":
				this.handleNotification(message.notification);
				break;

			case "notification_dismissed":
				useNotificationStore
					.getState()
					.removeNotification(message.notification_id);
				break;

			case "platform_job_updated":
				this.platformJobUpdateCallbacks
					.get(message.job.id)
					?.forEach((callback) => callback(message.job));
				this.allPlatformJobUpdateCallbacks.forEach((callback) =>
					callback(message.job),
				);
				break;

			case "progress":
				// Aggregated package-install progress (one rolling line across workers)
				this.packageProgressCallbacks.forEach((cb) => cb(message));
				break;

			case "event_created":
			case "event_updated":
				this.eventSourceUpdateCallbacks
					.get(message.event.event_source_id)
					?.forEach((cb) => cb(message));
				break;

			case "chat_run_event":
				// Compare against registered ids: CodeQL rejects calling a
				// function looked up by a key from the message.
				for (const [conversationId, callback] of this
					.chatStreamCallbacks) {
					if (conversationId === message.conversation_id) {
						callback(message);
						break;
					}
				}
				break;

			case "app_code_file_update":
				this.appCodeFileUpdateCallbacks
					.get(message.appId)
					?.forEach((cb) => cb(message));
				break;

			case "app_published":
				this.appPublishedUpdateCallbacks
					.get(message.appId)
					?.forEach((cb) => cb(message));
				break;

			// File activity events from CLI push/watch
			case "file_push":
			case "watch_start":
			case "watch_stop":
				this.fileActivityCallbacks.forEach((cb) => cb(message));
				break;

			case "agent_run_update":
				this.agentRunUpdateCallbacks.forEach((cb) => cb(message));
				break;

			case "agent_run_step":
				this.agentRunStepCallbacks
					.get(message.run_id)
					?.forEach((cb) => cb(message));
				break;

			case "summary_backfill_update":
				this.summaryBackfillCallbacks
					.get(message.job_id)
					?.forEach((cb) => cb(message));
				break;

			// Pool/worker message types for diagnostics
			case "worker_heartbeat":
			case "worker_offline":
				this.poolMessageCallbacks.forEach((cb) => cb(message));
				break;
		}
	}

	private dispatchExecutionUpdate(
		message: { type: "execution_update"; executionId: string } & Record<
			string,
			unknown
		>,
	) {
		const status = message["status"] as string;
		const timestamp =
			(message["timestamp"] as string) || new Date().toISOString();
		const durationMs = message["duration_ms"] as number | undefined;

		// Queue visibility fields
		const queuePosition = message["queuePosition"] as number | undefined;
		const waitReason = message["waitReason"] as WaitReason | undefined;
		const availableMemoryMb = message["availableMemoryMb"] as
			number | undefined;
		const requiredMemoryMb = message["requiredMemoryMb"] as
			number | undefined;

		const update: ExecutionUpdate = {
			executionId: message.executionId,
			status,
			isComplete:
				status === "Success" ||
				status === "Failed" ||
				status === "CompletedWithErrors" ||
				status === "Timeout" ||
				status === "Cancelled",
			...(queuePosition !== undefined ? { queuePosition } : {}),
			...(waitReason !== undefined ? { waitReason } : {}),
			...(availableMemoryMb !== undefined ? { availableMemoryMb } : {}),
			...(requiredMemoryMb !== undefined ? { requiredMemoryMb } : {}),
		};

		// Dispatch to execution-specific callbacks
		const callbacks = this.executionUpdateCallbacks.get(
			message.executionId,
		);
		callbacks?.forEach((cb) => cb(update));

		// Dispatch to global callbacks (for history page)
		const completedAt = message["completed_at"] as string | undefined;
		const historyUpdate: HistoryUpdate = {
			execution_id: update.executionId,
			workflow_name: (message["workflow_name"] as string) || "",
			status: update.status,
			executed_by: (message["executed_by"] as string) || "",
			executed_by_name: (message["executed_by_name"] as string) || "",
			started_at: (message["started_at"] as string) || "",
			timestamp,
			...(completedAt !== undefined ? { completed_at: completedAt } : {}),
			...(durationMs !== undefined ? { duration_ms: durationMs } : {}),
		};
		this.historyUpdateCallbacks.forEach((cb) => cb(historyUpdate));
	}

	private dispatchExecutionQueueUpdate(
		message: { type: "execution_queue_update" } & ExecutionQueueUpdate,
	) {
		const update: ExecutionQueueUpdate = {
			executionId: message.executionId,
			queuePosition: message.queuePosition,
			waitReason: message.waitReason,
		};
		const callbacks = this.executionQueueUpdateCallbacks.get(
			update.executionId,
		);
		callbacks?.forEach((cb) => cb(update));
	}

	private dispatchHistoryUpdate(
		message: { type: "history_update" } & Record<string, unknown>,
	) {
		const historyUpdate: HistoryUpdate = {
			execution_id: (message["execution_id"] as string) || "",
			workflow_name: (message["workflow_name"] as string) || "",
			status: (message["status"] as string) || "",
			executed_by: (message["executed_by"] as string) || "",
			executed_by_name: (message["executed_by_name"] as string) || "",
			org_id: message["org_id"] as string | undefined,
			started_at: (message["started_at"] as string) || "",
			completed_at: message["completed_at"] as string | undefined,
			duration_ms: message["duration_ms"] as number | undefined,
			timestamp:
				(message["timestamp"] as string) || new Date().toISOString(),
		};
		this.historyUpdateCallbacks.forEach((cb) => cb(historyUpdate));
	}

	private dispatchExecutionLog(
		message: { type: "execution_log"; executionId: string } & Record<
			string,
			unknown
		>,
	) {
		const sequence = message["sequence"] as number | undefined;
		const data = message["data"] as Record<string, unknown> | undefined;

		const log: ExecutionLog = {
			executionId: message.executionId,
			timestamp:
				(message["timestamp"] as string) || new Date().toISOString(),
			level: (message["level"] as string) || "info",
			message: (message["message"] as string) || "",
			...(sequence !== undefined ? { sequence } : {}),
			...(data !== undefined ? { data } : {}),
		};

		const callbacks = this.executionLogCallbacks.get(message.executionId);
		callbacks?.forEach((cb) => cb(log));
	}

	private dispatchServiceLog(
		message: { type: "service_log"; service_id: string } & Record<
			string,
			unknown
		>,
	) {
		const log: ServiceLog = {
			serviceId: message.service_id,
			attemptId: (message["attempt_id"] as string) || "",
			timestamp:
				(message["timestamp"] as string) || new Date().toISOString(),
			level: (message["level"] as string) || "info",
			message: (message["message"] as string) || "",
		};

		const callbacks = this.serviceLogCallbacks.get(message.service_id);
		callbacks?.forEach((cb) => cb(log));
	}

	/**
	 * Handle notification message from backend
	 */
	private handleNotification(payload: NotificationPayload) {
		// Convert snake_case to camelCase for frontend
		const notification: Notification = {
			id: payload.id,
			category: payload.category,
			title: payload.title,
			description: payload.description ?? null,
			status: payload.status,
			percent: payload.percent ?? null,
			error: payload.error ?? null,
			result: payload.result ?? null,
			metadata: payload.metadata ?? null,
			createdAt: payload.created_at,
			updatedAt: payload.updated_at,
			userId: payload.user_id,
		};

		useNotificationStore.getState().setNotification(notification);
	}

	private reconcileChannels(channels: Iterable<string>) {
		for (const channel of channels) {
			this.reconcileChannel(channel);
		}
	}

	private reconcileChannel(channel: string) {
		if (this.desiredChannels.has(channel)) {
			if (
				!this.subscribedChannels.has(channel) &&
				!this.pendingSubscriptions.has(channel)
			) {
				void this.subscribe(channel);
			}
			return;
		}

		if (this.subscribedChannels.has(channel)) {
			void this.unsubscribe(channel);
		}
	}

	/**
	 * Subscribe to a channel
	 */
	async subscribe(channel: string): Promise<void> {
		this.desiredChannels.add(channel);
		if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
			return;
		}
		if (
			this.subscribedChannels.has(channel) ||
			this.pendingSubscriptions.has(channel)
		) {
			return;
		}

		this.pendingSubscriptions.add(channel);
		this.ws.send(
			JSON.stringify({
				type: "subscribe",
				channels: [channel],
			}),
		);
	}

	/**
	 * Unsubscribe from a channel
	 */
	async unsubscribe(channel: string): Promise<void> {
		this.desiredChannels.delete(channel);
		if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
			return;
		}

		this.ws.send(
			JSON.stringify({
				type: "unsubscribe",
				channel,
			}),
		);
	}

	/**
	 * Subscribe to execution updates for a specific execution
	 */
	onExecutionUpdate(
		executionId: string,
		callback: ExecutionUpdateCallback,
	): () => void {
		return addKeyedCallback(
			this.executionUpdateCallbacks,
			executionId,
			callback,
		);
	}

	/**
	 * Subscribe to queue metadata advisories for a specific execution.
	 */
	onExecutionQueueUpdate(
		executionId: string,
		callback: ExecutionQueueUpdateCallback,
	): () => void {
		return addKeyedCallback(
			this.executionQueueUpdateCallbacks,
			executionId,
			callback,
		);
	}

	/**
	 * Subscribe to execution logs for a specific execution
	 */
	onExecutionLog(
		executionId: string,
		callback: ExecutionLogCallback,
	): () => void {
		return addKeyedCallback(
			this.executionLogCallbacks,
			executionId,
			callback,
		);
	}

	/**
	 * Connect to a specific service (log streaming channel)
	 */
	async connectToService(serviceId: string): Promise<void> {
		const channel = `service:${serviceId}`;
		await this.connect([channel]);
	}

	/**
	 * Subscribe to live log lines for a specific service
	 */
	onServiceLog(
		serviceId: string,
		callback: ServiceLogCallback,
	): () => void {
		return addKeyedCallback(this.serviceLogCallbacks, serviceId, callback);
	}

	/**
	 * Subscribe to new execution notifications
	 */
	onNewExecution(callback: NewExecutionCallback): () => void {
		this.newExecutionCallbacks.add(callback);
		return () => {
			this.newExecutionCallbacks.delete(callback);
		};
	}

	/**
	 * Subscribe to history page updates
	 */
	onHistoryUpdate(callback: HistoryUpdateCallback): () => void {
		this.historyUpdateCallbacks.add(callback);
		return () => {
			this.historyUpdateCallbacks.delete(callback);
		};
	}

	/**
	 * Subscribe to aggregated package-install progress events
	 */
	onPackageProgress(callback: PackageProgressCallback): () => void {
		this.packageProgressCallbacks.add(callback);
		return () => {
			this.packageProgressCallbacks.delete(callback);
		};
	}

	/**
	 * Subscribe to event source updates for real-time event streaming
	 */
	onEventSourceUpdate(
		sourceId: string,
		callback: EventSourceUpdateCallback,
	): () => void {
		return addKeyedCallback(
			this.eventSourceUpdateCallbacks,
			sourceId,
			callback,
		);
	}

	/**
	 * Subscribe to chat stream chunks for a specific conversation.
	 * Replaces any existing callback - only one callback per conversation.
	 */
	onChatStream(
		conversationId: string,
		callback: ChatStreamCallback,
	): () => void {
		// Simply set (replaces any existing - no duplicates possible)
		this.chatStreamCallbacks.set(conversationId, callback);

		// Return unsubscribe function
		return () => {
			// Only delete if this is still the registered callback
			if (this.chatStreamCallbacks.get(conversationId) === callback) {
				this.chatStreamCallbacks.delete(conversationId);
			}
		};
	}

	/**
	 * Connect to a chat conversation channel
	 */
	async connectToChat(conversationId: string): Promise<void> {
		const channel = `chat:${conversationId}`;
		await this.connect([channel]);
	}

	/**
	 * Connect to an app's draft channel for live updates
	 */
	async connectToAppDraft(appId: string): Promise<void> {
		const channel = `app:draft:${appId}`;
		await this.connect([channel]);
	}

	/**
	 * Connect to an app's live channel for publish notifications
	 */
	async connectToAppLive(appId: string): Promise<void> {
		const channel = `app:live:${appId}`;
		await this.connect([channel]);
	}

	/**
	 * Subscribe to code file updates for an app (code engine)
	 * Includes full source/compiled content for real-time preview
	 */
	onAppCodeFileUpdate(
		appId: string,
		callback: AppCodeFileUpdateCallback,
	): () => void {
		return addKeyedCallback(
			this.appCodeFileUpdateCallbacks,
			appId,
			callback,
		);
	}

	/**
	 * Subscribe to publish events for an app
	 */
	onAppPublished(
		appId: string,
		callback: AppPublishedUpdateCallback,
	): () => void {
		return addKeyedCallback(
			this.appPublishedUpdateCallbacks,
			appId,
			callback,
		);
	}

	/**
	 * Observe the durable HTTP job contract over the user's existing
	 * notification WebSocket channel.
	 */
	onPlatformJobUpdate(
		jobId: string,
		callback: PlatformJobUpdateCallback,
	): () => void {
		return addKeyedCallback(
			this.platformJobUpdateCallbacks,
			jobId,
			callback,
		);
	}

	/** Observe every visible platform-job update on subscribed channels. */
	onAnyPlatformJobUpdate(callback: PlatformJobUpdateCallback): () => void {
		this.allPlatformJobUpdateCallbacks.add(callback);
		return () => {
			this.allPlatformJobUpdateCallbacks.delete(callback);
		};
	}

	/**
	 * Subscribe to pool/worker updates for diagnostics
	 */
	onPoolMessage(callback: PoolMessageCallback): () => void {
		this.poolMessageCallbacks.add(callback);
		return () => {
			this.poolMessageCallbacks.delete(callback);
		};
	}

	/**
	 * Subscribe to file activity events (push/watch from CLI)
	 */
	onFileActivity(callback: FileActivityCallback): () => void {
		this.fileActivityCallbacks.add(callback);
		return () => {
			this.fileActivityCallbacks.delete(callback);
		};
	}

	/**
	 * Subscribe to agent run updates (list page)
	 */
	onAgentRunUpdate(callback: AgentRunUpdateCallback): () => void {
		this.agentRunUpdateCallbacks.add(callback);
		return () => {
			this.agentRunUpdateCallbacks.delete(callback);
		};
	}

	/**
	 * Subscribe to agent run step updates (detail page)
	 */
	onAgentRunStep(runId: string, callback: AgentRunStepCallback): () => void {
		return addKeyedCallback(this.agentRunStepCallbacks, runId, callback);
	}

	/**
	 * Subscribe to progress updates for a summary backfill job.
	 */
	onSummaryBackfillUpdate(
		jobId: string,
		callback: SummaryBackfillUpdateCallback,
	): () => void {
		return addKeyedCallback(this.summaryBackfillCallbacks, jobId, callback);
	}

	/**
	 * Start ping interval for keeping connection alive.
	 * 15 seconds is a safe interval that works with most load balancers
	 * (GKE defaults to 30s, CloudFlare to 100s).
	 */
	private startPingInterval() {
		this.pingInterval = setInterval(() => {
			if (this.ws?.readyState === WebSocket.OPEN) {
				this.ws.send(JSON.stringify({ type: "ping" }));
			}
		}, 15000);
	}

	/**
	 * Stop ping interval
	 */
	private stopPingInterval() {
		if (this.pingInterval) {
			clearInterval(this.pingInterval);
			this.pingInterval = null;
		}
	}

	/**
	 * Disconnect from WebSocket
	 */
	async disconnect(): Promise<void> {
		if (this.reconnectTimeout) {
			clearTimeout(this.reconnectTimeout);
			this.reconnectTimeout = null;
		}

		this.stopPingInterval();
		this.desiredChannels.clear();
		this.pendingSubscriptions.clear();
		this.subscribedChannels.clear();

		const socket = this.ws;
		this.connectionGeneration++;
		this.ws = null;
		this.connectionSessionKey = null;
		this.connectionPromise = null;
		this.isConnecting = false;
		socket?.close(1000, "Normal closure");
	}

	/**
	 * Check if currently connected
	 */
	isConnected(): boolean {
		return this.ws?.readyState === WebSocket.OPEN;
	}

	/**
	 * Subscribe to connection status changes
	 */
	onConnectionStatusChange(
		callback: (connected: boolean) => void,
	): () => void {
		this.connectionStatusCallbacks.add(callback);
		return () => {
			this.connectionStatusCallbacks.delete(callback);
		};
	}
}

// Export singleton instance
export const webSocketService = new WebSocketService();
