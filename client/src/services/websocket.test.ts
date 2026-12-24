import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
	ACCESS_TOKEN_KEY,
	EMBED_TOKEN_KEY,
	setImpersonationToken,
} from "@/lib/auth-token";
import { useNotificationStore } from "@/stores/notificationStore";
import { type PlatformJobUpdate, webSocketService } from "./websocket";

class MockWebSocket {
	static readonly OPEN = 1;
	static urls: string[] = [];
	static instances: MockWebSocket[] = [];
	readonly readyState = MockWebSocket.OPEN;
	onopen: ((event: Event) => void) | null = null;
	onmessage: ((event: MessageEvent) => void) | null = null;
	onerror: ((event: Event) => void) | null = null;
	onclose: ((event: CloseEvent) => void) | null = null;
	private listeners = new Map<string, Set<(event: Event) => void>>();

	constructor(url: string) {
		MockWebSocket.urls.push(url);
		MockWebSocket.instances.push(this);
		queueMicrotask(() => this.emit("open"));
	}

	addEventListener(type: string, listener: (event: Event) => void) {
		const listeners = this.listeners.get(type) ?? new Set();
		listeners.add(listener);
		this.listeners.set(type, listeners);
	}

	send() {}

	close() {
		this.emit("close", { code: 1000 } as CloseEvent);
	}

	emit(type: string, event: Event = new Event(type)) {
		if (type === "open") this.onopen?.(event);
		if (type === "close") this.onclose?.(event as CloseEvent);
		for (const listener of this.listeners.get(type) ?? []) listener(event);
	}
}

const socketService = webSocketService as unknown as {
	_connect(channels: string[]): Promise<void>;
	disconnect(): Promise<void>;
};

beforeEach(() => {
	localStorage.clear();
	sessionStorage.clear();
	MockWebSocket.urls = [];
	MockWebSocket.instances = [];
	vi.stubGlobal("WebSocket", MockWebSocket);
});

afterEach(async () => {
	await socketService.disconnect();
	vi.unstubAllGlobals();
	localStorage.clear();
	sessionStorage.clear();
});

describe("platform WebSocket authentication", () => {
	it("reports a background handshake failure without an unhandled rejection", async () => {
		vi.useFakeTimers();
		const error = vi.spyOn(console, "error").mockImplementation(() => {});
		const status = vi.fn();
		const unsubscribe = webSocketService.onConnectionStatusChange(status);
		try {
			webSocketService.connectInBackground(["agent-runs"]);
			MockWebSocket.instances[0].emit("close", { code: 1006 } as CloseEvent);
			await vi.advanceTimersByTimeAsync(0);
			expect(status).toHaveBeenCalledWith(false);
			expect(webSocketService.isConnected()).toBe(false);
			expect(error).toHaveBeenCalledExactlyOnceWith(
				"[WebSocket] Background connection failed:",
				expect.objectContaining({ message: "WebSocket closed before connection completed" }),
			);
		} finally {
			unsubscribe();
			error.mockRestore();
			vi.useRealTimers();
		}
	});

	it("rejects an explicitly awaited handshake failure", async () => {
		const failure = expect(webSocketService.connect()).rejects.toThrow("WebSocket closed before connection completed");
		MockWebSocket.instances[0].emit("close", { code: 1000 } as CloseEvent);
		await failure;
		expect(webSocketService.isConnected()).toBe(false);
	});

	it("reuses a rotated family and replaces another session without old frames", async () => {
		const token = (sid: string, jti: string) => `header.${btoa(JSON.stringify({ sub: "person", sid, jti }))}.signature`;
		localStorage.setItem(ACCESS_TOKEN_KEY, token("family-a", "first"));
		await webSocketService.connect(["execution:old"]);
		const old = MockWebSocket.instances[0];
		localStorage.setItem(ACCESS_TOKEN_KEY, token("family-a", "rotated"));
		await webSocketService.connect();
		expect(MockWebSocket.instances).toHaveLength(1);
		localStorage.setItem(ACCESS_TOKEN_KEY, token("family-b", "fresh-login"));
		await webSocketService.connect();
		expect(MockWebSocket.instances).toHaveLength(2);
		expect(new URL(MockWebSocket.urls[1]).searchParams.getAll("channels")).toEqual([]);
		old.onmessage?.({ data: JSON.stringify({ type: "connected", channels: [], userId: "old-person" }) } as MessageEvent);
		expect(webSocketService.getUserId()).toBeNull();
		MockWebSocket.instances[1].onmessage?.({ data: JSON.stringify({ type: "connected", channels: [], userId: "person" }) } as MessageEvent);
		expect(webSocketService.getUserId()).toBe("person");
		old.onclose?.({ code: 1000 } as CloseEvent);
		expect(webSocketService.isConnected()).toBe(true);
	});

	it("replaces an in-flight previous session without canceling the new connection", async () => {
		const token = (sid: string) => `header.${btoa(JSON.stringify({ sub: "person", sid }))}.signature`;
		localStorage.setItem(ACCESS_TOKEN_KEY, token("old-family"));
		const oldConnection = webSocketService.connect(["execution:old"]);
		localStorage.setItem(ACCESS_TOKEN_KEY, token("new-family"));
		const newConnection = webSocketService.connect(["execution:new"]);
		await Promise.all([oldConnection, newConnection]);
		expect(MockWebSocket.instances).toHaveLength(2);
		expect(new URL(MockWebSocket.urls[1]).searchParams.getAll("channels")).toEqual(["execution:new"]);
		expect(webSocketService.isConnected()).toBe(true);
	});

	it("stores a notification without logging its untrusted payload", async () => {
		const warning = vi.spyOn(console, "warn").mockImplementation(() => {});
		useNotificationStore.getState().clearNotifications();
		try {
			await webSocketService.connect();
			MockWebSocket.instances[0].onmessage?.({ data: JSON.stringify({
				type: "notification_created", notification: {
					id: "notice", category: "system", title: "User\ninput", description: null,
					status: "completed", percent: null, error: null, result: null, metadata: null,
					created_at: "2026-11-07T00:00:00Z", updated_at: "2026-11-07T00:00:00Z", user_id: "person",
				},
			}) } as MessageEvent);
			expect(useNotificationStore.getState().notifications).toEqual([
				expect.objectContaining({ id: "notice", title: "User\ninput", status: "completed" }),
			]);
			expect(warning).not.toHaveBeenCalled();
		} finally {
			warning.mockRestore();
			useNotificationStore.getState().clearNotifications();
		}
	});

	it("does not reconnect after a 4001 when session refresh fails", async () => {
		vi.useFakeTimers();
		vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 401 })));
		const connected = socketService._connect(["notifications"]);
		await vi.runAllTicks();
		await connected;

		MockWebSocket.instances[0].emit("close", { code: 4001 } as CloseEvent);
		await vi.advanceTimersByTimeAsync(2_000);

		expect(MockWebSocket.urls).toHaveLength(1);
		vi.useRealTimers();
	});

	it("reconnects after an outage longer than the first few retries", async () => {
		class RefusedWebSocket extends MockWebSocket {
			override emit(type: string, event?: Event) {
				if (type === "open") super.emit("close", { code: 1006 } as CloseEvent);
				else super.emit(type, event);
			}
		}
		vi.useFakeTimers();
		const error = vi.spyOn(console, "error").mockImplementation(() => {});
		try {
			vi.stubGlobal("WebSocket", RefusedWebSocket);
			webSocketService.connectInBackground(["notifications"]);
			await vi.advanceTimersByTimeAsync(5 * 60_000);
			expect(webSocketService.isConnected()).toBe(false);

			vi.stubGlobal("WebSocket", MockWebSocket);
			await vi.advanceTimersByTimeAsync(30_000);

			expect(webSocketService.isConnected()).toBe(true);
		} finally {
			error.mockRestore();
			vi.useRealTimers();
		}
	});

	it("keeps the impersonation handshake free of a bearer query token", async () => {
		localStorage.setItem(ACCESS_TOKEN_KEY, "operator-token");
		setImpersonationToken("impersonated-token");

		await socketService._connect(["notifications"]);

		const url = new URL(MockWebSocket.urls[0]);
		expect(url.searchParams.has("token")).toBe(false);
		expect(url.searchParams.getAll("channels")).toEqual(["notifications"]);
	});

	it("keeps the normal session cookie-only handshake free of a token query", async () => {
		localStorage.setItem(ACCESS_TOKEN_KEY, "operator-token");

		await socketService._connect(["notifications"]);

		const url = new URL(MockWebSocket.urls[0]);
		expect(url.searchParams.has("token")).toBe(false);
	});

	it("keeps the existing embed token handshake in the query", async () => {
		const embedToken = `header.${btoa(JSON.stringify({ embed: true }))}.signature`;
		sessionStorage.setItem(EMBED_TOKEN_KEY, embedToken);

		await socketService._connect(["notifications"]);

		const url = new URL(MockWebSocket.urls[0]);
		expect(url.searchParams.get("token")).toBe(embedToken);
	});
});

describe("execution queue WebSocket contract", () => {
	it("routes queue advisories only to execution queue subscribers", () => {
		const queueCallback = vi.fn();
		const executionCallback = vi.fn();
		const historyCallback = vi.fn();
		const unsubscribeQueue = webSocketService.onExecutionQueueUpdate(
			"execution-1",
			queueCallback,
		);
		const unsubscribeExecution = webSocketService.onExecutionUpdate(
			"execution-1",
			executionCallback,
		);
		const unsubscribeHistory = webSocketService.onHistoryUpdate(historyCallback);

		(
			webSocketService as unknown as {
				handleMessage(message: unknown): void;
			}
		).handleMessage({
			type: "execution_queue_update",
			executionId: "execution-1",
			queuePosition: 3,
			waitReason: "queued",
		});

		expect(queueCallback).toHaveBeenCalledExactlyOnceWith({
			executionId: "execution-1",
			queuePosition: 3,
			waitReason: "queued",
		});
		expect(executionCallback).not.toHaveBeenCalled();
		expect(historyCallback).not.toHaveBeenCalled();

		unsubscribeQueue();
		unsubscribeExecution();
		unsubscribeHistory();
	});
});

describe("platform-job WebSocket contract", () => {
	it("dispatches the same durable snapshot by job id", () => {
		const callback = vi.fn();
		const unsubscribe = webSocketService.onPlatformJobUpdate(
			"job-1",
			callback,
		);
		const job = {
			id: "job-1",
			job_type: "application.publish",
			payload_version: 1,
			organization_id: null,
			resource_type: "application",
			resource_id: "app-1",
			resource_lock_key: null,
			priority: 100,
			title: "Publishing Test",
			action_url: "/apps/test/edit",
			execution_backend: "local",
			requested_by_user_id: "user-1",
			requested_by_name: "Dev",
			status: "running",
			progress: {
				phase: "promoting current bundle",
				current: 2,
				total: 3,
				percent: 66,
			},
			revision: 4,
			attempt: 1,
			max_attempts: 2,
			can_cancel: false,
			result: null,
			error: null,
			notification_id: "notification-1",
			started_at: "2026-07-28T12:00:00Z",
			completed_at: null,
			created_at: "2026-07-28T12:00:00Z",
			updated_at: "2026-07-28T12:00:01Z",
		} satisfies PlatformJobUpdate;

		(
			webSocketService as unknown as {
				handleMessage(message: unknown): void;
			}
		).handleMessage({ type: "platform_job_updated", job });

		expect(callback).toHaveBeenCalledOnce();
		expect(callback).toHaveBeenCalledWith(job);
		unsubscribe();
	});

	it("dispatches updates to global observers", () => {
		const callback = vi.fn();
		const unsubscribe = webSocketService.onAnyPlatformJobUpdate(callback);
		const job = {
			id: "job-2",
			job_type: "solution.deploy",
			payload_version: 1,
			organization_id: null,
			resource_type: "solution_deploy",
			resource_id: "deploy-1",
			resource_lock_key: null,
			priority: 500,
			title: "Solution deploy",
			action_url: "/solutions/solution-1",
			execution_backend: "local",
			requested_by_user_id: "user-1",
			requested_by_name: "Dev",
			status: "queued",
			progress: { phase: "Queued", current: 0, total: null, percent: 0 },
			revision: 1,
			attempt: 0,
			max_attempts: 2,
			can_cancel: true,
			result: null,
			error: null,
			notification_id: null,
			started_at: null,
			completed_at: null,
			created_at: "2026-08-23T12:00:00Z",
			updated_at: "2026-08-23T12:00:00Z",
		} satisfies PlatformJobUpdate;

		(
			webSocketService as unknown as {
				handleMessage(message: unknown): void;
			}
		).handleMessage({ type: "platform_job_updated", job });

		expect(callback).toHaveBeenCalledWith(job);
		unsubscribe();
	});
});

describe("chat WebSocket contract", () => {
	it("dispatches durable chat run envelopes by conversation", () => {
		const callback = vi.fn();
		const unsubscribe = webSocketService.onChatStream(
			"conversation-1",
			callback,
		);
		const event = {
			type: "chat_run_event",
			protocol_version: 1,
			event_id: "event-1",
			sequence: 2,
			conversation_id: "conversation-1",
			run_id: "run-1",
			occurred_at: "2026-09-02T12:00:00Z",
			kind: "delta",
			status: "running",
			payload: { type: "delta", content: "hello" },
		};

		(
			webSocketService as unknown as {
				handleMessage(message: unknown): void;
			}
		).handleMessage(event);

		expect(callback).toHaveBeenCalledWith(event);
		unsubscribe();
	});

	it("reopens a closed socket even when the chat channel is remembered", async () => {
		const service = webSocketService as unknown as {
			ws: WebSocket | null;
			subscribedChannels: Set<string>;
			connect(channels: string[]): Promise<void>;
			connectToChat(conversationId: string): Promise<void>;
		};
		const channel = "chat:conversation-reconnect";
		service.ws = null;
		service.subscribedChannels.add(channel);
		const connect = vi
			.spyOn(service, "connect")
			.mockResolvedValue(undefined);

		await service.connectToChat("conversation-reconnect");

		expect(connect).toHaveBeenCalledWith([channel]);
		service.subscribedChannels.delete(channel);
		connect.mockRestore();
	});

	it("does not dispatch unversioned direct chat chunks", () => {
		const callback = vi.fn();
		const unsubscribe = webSocketService.onChatStream(
			"conversation-strict",
			callback,
		);

		(
			webSocketService as unknown as {
				handleMessage(message: unknown): void;
			}
		).handleMessage({
			type: "delta",
			conversation_id: "conversation-strict",
			content: "legacy",
		});

		expect(callback).not.toHaveBeenCalled();
		unsubscribe();
	});
});

describe("channel subscription lifecycle", () => {
	it("subscribes channels requested before the connection acknowledgement without releasing implicit channels", async () => {
		const service = webSocketService as unknown as {
			ws: Pick<WebSocket, "readyState" | "send"> | null;
			subscribedChannels: Set<string>;
			subscribe(channel: string): Promise<void>;
			unsubscribe(channel: string): Promise<void>;
			handleMessage(message: unknown): void;
		};
		const requestedChannel = "notification:before-connected";
		const implicitChannel = "user:server-provided";
		const send = vi.fn();

		try {
			service.ws = null;
			await service.subscribe(requestedChannel);
			service.ws = { readyState: WebSocket.OPEN, send };
			service.handleMessage({
				type: "connected",
				channels: [implicitChannel],
				userId: "server-provided",
			});

			expect(send).toHaveBeenCalledWith(
				JSON.stringify({ type: "subscribe", channels: [requestedChannel] }),
			);
			expect(send).not.toHaveBeenCalledWith(
				JSON.stringify({ type: "unsubscribe", channel: implicitChannel }),
			);
		} finally {
			service.handleMessage({ type: "subscribed", channel: requestedChannel });
			await service.unsubscribe(requestedChannel);
			service.handleMessage({ type: "unsubscribed", channel: requestedChannel });
			service.ws = null;
			service.subscribedChannels.delete(implicitChannel);
		}
	});

	it("does not reconnect a channel released while disconnected", async () => {
		const service = webSocketService as unknown as {
			connect(channels: string[]): Promise<void>;
			unsubscribe(channel: string): Promise<void>;
			disconnect(): Promise<void>;
		};
		const sockets: Array<{
			url: string;
			onclose: ((event: CloseEvent) => void) | null;
		}> = [];
		const retainedChannel = "notification:retained";
		const releasedChannel = "notification:released";

		class FakeWebSocket {
			static OPEN = 1;
			readyState = FakeWebSocket.OPEN;
			onopen: ((event: Event) => void) | null = null;
			onclose: ((event: CloseEvent) => void) | null = null;
			onmessage: ((event: MessageEvent) => void) | null = null;
			onerror: ((event: Event) => void) | null = null;
			url: string;

			constructor(url: string) {
				this.url = url;
				sockets.push(this);
				queueMicrotask(() => this.onopen?.(new Event("open")));
			}

			addEventListener(type: string, listener: EventListenerOrEventListenerObject) {
				if (type === "open") {
					queueMicrotask(() => {
						if (typeof listener === "function") {
							listener(new Event("open"));
						}
					});
				}
			}

			send() {}
			close() {}
		}

		vi.useFakeTimers();
		vi.stubGlobal("WebSocket", FakeWebSocket);
		try {
			const connect = service.connect([retainedChannel, releasedChannel]);
			await vi.runAllTicks();
			await connect;

			sockets[0].onclose?.({ code: 1006 } as CloseEvent);
			await service.unsubscribe(releasedChannel);
			await vi.advanceTimersByTimeAsync(2000);

			expect(sockets).toHaveLength(2);
			expect(sockets[1].url).toContain(
				`channels=${encodeURIComponent(retainedChannel)}`,
			);
			expect(sockets[1].url).not.toContain(
				encodeURIComponent(releasedChannel),
			);
		} finally {
			await service.disconnect();
			vi.unstubAllGlobals();
			vi.useRealTimers();
		}
	});

	it("restores a re-requested channel after its delayed unsubscribe acknowledgement", async () => {
		const service = webSocketService as unknown as {
			ws: Pick<WebSocket, "readyState" | "send"> | null;
			subscribedChannels: Set<string>;
			connect(channels: string[]): Promise<void>;
			subscribe(channel: string): Promise<void>;
			unsubscribe(channel: string): Promise<void>;
			handleMessage(message: unknown): void;
		};
		const channel = "notification:user-regression";
		const send = vi.fn();
		const sentMessages: Array<{
			type: string;
			channel?: string;
			channels?: string[];
		}> = [];
		send.mockImplementation((message: string) => {
			sentMessages.push(
				JSON.parse(message) as {
					type: string;
					channel?: string;
					channels?: string[];
				},
			);
		});
		service.ws = { readyState: WebSocket.OPEN, send };

		try {
			await service.subscribe(channel);
			service.handleMessage({ type: "subscribed", channel });

			await service.unsubscribe(channel);
			await service.connect([channel]);
			service.handleMessage({ type: "unsubscribed", channel });
		} finally {
			service.handleMessage({ type: "subscribed", channel });
			service.ws = null;
			await service.unsubscribe(channel);
			service.subscribedChannels.delete(channel);
		}

		expect(sentMessages.at(-1)).toEqual({
			type: "subscribe",
			channels: [channel],
		});
	});
});

describe("service log streaming contract", () => {
	it("dispatches bridged attempt lines by service id", () => {
		const callback = vi.fn();
		const unsubscribe = webSocketService.onServiceLog(
			"svc-1",
			callback,
		);

		(
			webSocketService as unknown as {
				handleMessage(message: unknown): void;
			}
		).handleMessage({
			type: "service_log",
			service_id: "svc-1",
			attempt_id: "att-1",
			level: "INFO",
			message: "bridged live",
			timestamp: "2026-09-21T12:00:00+00:00",
		});

		expect(callback).toHaveBeenCalledOnce();
		expect(callback).toHaveBeenCalledWith({
			serviceId: "svc-1",
			attemptId: "att-1",
			timestamp: "2026-09-21T12:00:00+00:00",
			level: "INFO",
			message: "bridged live",
		});
		unsubscribe();
	});

	it("does not leak lines across services", () => {
		const callback = vi.fn();
		const unsubscribe = webSocketService.onServiceLog(
			"svc-1",
			callback,
		);

		(
			webSocketService as unknown as {
				handleMessage(message: unknown): void;
			}
		).handleMessage({
			type: "service_log",
			service_id: "svc-2",
			attempt_id: "att-9",
			level: "INFO",
			message: "other service",
			timestamp: "2026-09-21T12:00:00+00:00",
		});

		expect(callback).not.toHaveBeenCalled();
		unsubscribe();
	});
});
