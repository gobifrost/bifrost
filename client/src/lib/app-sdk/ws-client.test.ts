import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setBifrostTransport } from "./tables";
import type { PlatformAuthBridge } from "./transport";
import type { TableChangeMessage } from "./ws-client";
import {
  SHARED_SOCKET_IDLE_MS,
  buildWsUrl,
  holdSharedSocket,
  subscribeToFiles,
  subscribeToTable,
} from "./ws-client";
import { subscribeToExecution } from "./execution-stream";

type MockEvent = { data?: string; code?: number };

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  sent: string[] = [];
  listeners: Record<string, ((event: MockEvent) => void)[]> = {};

  constructor(public url: string) {
    MockWebSocket.instances.push(this);
  }

  addEventListener(type: string, callback: (event: MockEvent) => void) {
    (this.listeners[type] ??= []).push(callback);
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.emit("close", { code: 1000 });
  }

  emit(type: string, event: MockEvent) {
    for (const callback of this.listeners[type] ?? []) callback(event);
  }
}

const active: (() => void)[] = [];
function track(stop: () => void): () => void {
  active.push(stop);
  return stop;
}

const TABLE_A = "11111111-1111-4111-8111-111111111111";
const TABLE_B = "22222222-2222-4222-8222-222222222222";

function frames(socket: MockWebSocket): Record<string, unknown>[] {
  return socket.sent.map((data) => JSON.parse(data) as Record<string, unknown>);
}

function receive(socket: MockWebSocket, message: Record<string, unknown>) {
  socket.emit("message", { data: JSON.stringify(message) });
}

beforeEach(() => {
  MockWebSocket.instances = [];
  vi.useFakeTimers();
  vi.spyOn(Math, "random").mockReturnValue(0.5);
  vi.stubGlobal("WebSocket", MockWebSocket);
});

afterEach(() => {
  // Release every subscription and let idle shared sockets close so the next
  // test starts without a pooled socket from this one.
  active.splice(0).forEach((stop) => stop());
  vi.runOnlyPendingTimers();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
	delete (globalThis as typeof globalThis & {
		__BIFROST_PLATFORM_AUTH_V1__?: PlatformAuthBridge;
	}).__BIFROST_PLATFORM_AUTH_V1__;
});

describe("subscribeToTable", () => {
  it("dispatches table invalidation frames to the subscriber", () => {
    const events: TableChangeMessage[] = [];
    const invalidation: TableChangeMessage = {
      type: "table_invalidated",
      table_id: "table-1",
    };
    const unsubscribe = subscribeToTable("table-1", null, (event) => {
      events.push(event);
    });

    MockWebSocket.instances[0].emit("message", {
      data: JSON.stringify(invalidation),
    });

    expect(events).toEqual([invalidation]);
    unsubscribe();
  });

  it("reconnects, resubscribes, and signals snapshot recovery after acknowledgement", () => {
    const events: Record<string, unknown>[] = [];
    const recovered = vi.fn();
    const unsubscribe = subscribeToTable(
      "table-1",
      { eq: [{ row: "status" }, "active"] },
      (event) => events.push(event),
      recovered,
    );

    const first = MockWebSocket.instances[0];
    first.emit("open", {});
    first.emit("message", {
			data: JSON.stringify({
				type: "subscribed",
				channel: "table:table-1",
			}),
    });
    expect(recovered).not.toHaveBeenCalled();

    first.emit("close", { code: 1012 });
    vi.advanceTimersByTime(500);

    const second = MockWebSocket.instances[1];
    second.emit("open", {});
    expect(JSON.parse(second.sent[0])).toEqual({
      type: "subscribe",
      channels: [
        {
          name: "table:table-1",
          filter: { eq: [{ row: "status" }, "active"] },
        },
      ],
    });
    expect(recovered).not.toHaveBeenCalled();

    second.emit("message", {
			data: JSON.stringify({
				type: "subscribed",
				channel: "table:table-1",
			}),
    });
    expect(recovered).toHaveBeenCalledTimes(1);
    expect(events).toHaveLength(2);
    unsubscribe();
  });

  it("cancels a scheduled reconnect when the caller unsubscribes", () => {
    const unsubscribe = subscribeToTable("table-1", null, () => {});
    MockWebSocket.instances[0].emit("close", { code: 1006 });

    unsubscribe();
    vi.advanceTimersByTime(60_000);

    expect(MockWebSocket.instances).toHaveLength(1);
  });

  it("requests a snapshot refresh when the initial handshake only succeeds after retry", () => {
    const recovered = vi.fn();
		const unsubscribe = subscribeToTable(
			"table-1",
			null,
			() => {},
			recovered,
		);
    MockWebSocket.instances[0].emit("close", { code: 1006 });

    vi.advanceTimersByTime(500);
    MockWebSocket.instances[1].emit("message", {
			data: JSON.stringify({
				type: "subscribed",
				channel: "table:table-1",
			}),
    });

    expect(recovered).toHaveBeenCalledTimes(1);
    unsubscribe();
  });

  it("treats an authorization close as terminal", () => {
    const unsubscribe = subscribeToTable("table-1", null, () => {});
    MockWebSocket.instances[0].emit("close", { code: 4003 });

    vi.advanceTimersByTime(60_000);

    expect(MockWebSocket.instances).toHaveLength(1);
    unsubscribe();
  });

	it("stops a 4001 reconnect when host refresh fails", async () => {
		const refreshAccessToken = vi.fn(async () => false);
		const handleAuthenticationFailure = vi.fn();
		(globalThis as typeof globalThis & {
			__BIFROST_PLATFORM_AUTH_V1__?: PlatformAuthBridge;
		}).__BIFROST_PLATFORM_AUTH_V1__ = {
			getAccessToken: () => "expired",
			canRefreshAccessToken: () => true,
			refreshAccessToken,
			handleAuthenticationFailure,
		};
		const unsubscribe = subscribeToTable("table-1", null, () => {});

		MockWebSocket.instances[0].emit("close", { code: 4001 });
		await Promise.resolve();

		expect(refreshAccessToken).toHaveBeenCalledOnce();
		expect(handleAuthenticationFailure).toHaveBeenCalledOnce();
		expect(MockWebSocket.instances).toHaveLength(1);
		unsubscribe();
	});

	it("waits for a tokenless CLI renewal acknowledgement before reconnecting", async () => {
		let acknowledge!: (success: boolean) => void;
		const refreshAccessToken = vi.fn(() => new Promise<boolean>((resolve) => { acknowledge = resolve; }));
		const handleAuthenticationFailure = vi.fn();
		(globalThis as typeof globalThis & {
			__BIFROST_PLATFORM_AUTH_V1__?: PlatformAuthBridge;
		}).__BIFROST_PLATFORM_AUTH_V1__ = {
			getAccessToken: () => null,
			canRefreshAccessToken: () => true,
			refreshAccessToken,
			handleAuthenticationFailure,
		};
		const unsubscribe = subscribeToTable("table-1", null, () => {});
		MockWebSocket.instances[0].emit("close", { code: 4001 });
		expect(refreshAccessToken).toHaveBeenCalledOnce();
		expect(MockWebSocket.instances).toHaveLength(1);
		acknowledge(true);
		await Promise.resolve();
		expect(MockWebSocket.instances).toHaveLength(2);
		expect(new URL(MockWebSocket.instances[1].url).searchParams.has("token")).toBe(false);
		expect(handleAuthenticationFailure).not.toHaveBeenCalled();
		unsubscribe();
	});
});

describe("shared realtime socket", () => {
  it("carries a page of table, file and execution subscriptions on one socket", () => {
    const tables = Array.from({ length: 7 }, (_, index) =>
      `${index}0000000-0000-4000-8000-000000000000`,
    );
    for (const id of tables) track(subscribeToTable(id, null, () => {}));
    track(subscribeToFiles("workspace", "docs/", null, () => {}));
    for (const id of ["e1", "e2", "e3"]) track(subscribeToExecution(id, () => {}));

    expect(MockWebSocket.instances).toHaveLength(1);
    const socket = MockWebSocket.instances[0];
    socket.emit("open", {});
    expect(frames(socket).map((frame) => (frame.channels as { name: string }[])[0].name)).toEqual([
      ...tables.map((id) => `table:${id}`),
      "files:workspace:docs/",
      "execution:e1",
      "execution:e2",
      "execution:e3",
    ]);
  });

  it("routes each frame only to the subscription it belongs to", () => {
    const a: unknown[] = [];
    const b: unknown[] = [];
    const execution: unknown[] = [];
    track(subscribeToTable(TABLE_A, null, (event) => a.push(event)));
    track(subscribeToTable(TABLE_B, null, (event) => b.push(event)));
    track(subscribeToExecution("e1", (event) => execution.push(event)));
    const socket = MockWebSocket.instances[0];
    socket.emit("open", {});

    receive(socket, { type: "document_change", table_id: TABLE_A, action: "insert", row: { id: "r1" } });
    receive(socket, { type: "table_invalidated", table_id: TABLE_B });
    receive(socket, { type: "execution_update", executionId: "e1", status: "Running" });
    receive(socket, { type: "execution_update", executionId: "other", status: "Running" });

    expect(a).toEqual([{ type: "document_change", table_id: TABLE_A, action: "insert", row: { id: "r1" } }]);
    expect(b).toEqual([{ type: "table_invalidated", table_id: TABLE_B }]);
    expect(execution).toEqual([{ type: "status", status: "Running", isTerminal: false }]);
  });

  it("reference counts identical subscriptions and unsubscribes after the last one", async () => {
    const first = vi.fn();
    const second = vi.fn();
    const secondReconnect = vi.fn();
    const stopFirst = subscribeToTable(TABLE_A, null, first);
    const socket = MockWebSocket.instances[0];
    socket.emit("open", {});
    receive(socket, { type: "subscribed", channel: `table:${TABLE_A}` });

    const stopSecond = subscribeToTable(TABLE_A, null, second, secondReconnect);
    await Promise.resolve();
    expect(frames(socket)).toHaveLength(1);
    // A late listener receives the acknowledgement as an initial subscribe,
    // not as a reconnect that would force a snapshot refresh.
    expect(second).toHaveBeenCalledWith({ type: "subscribed", channel: `table:${TABLE_A}` });
    expect(secondReconnect).not.toHaveBeenCalled();

    receive(socket, { type: "table_invalidated", table_id: TABLE_A });
    expect(first).toHaveBeenLastCalledWith({ type: "table_invalidated", table_id: TABLE_A });
    expect(second).toHaveBeenLastCalledWith({ type: "table_invalidated", table_id: TABLE_A });

    stopFirst();
    expect(frames(socket)).toHaveLength(1);
    stopSecond();
    expect(frames(socket)[1]).toEqual({ type: "unsubscribe", channel: `table:${TABLE_A}` });
  });

  it("places the same table with a different filter on another socket", () => {
    track(subscribeToTable(TABLE_A, null, () => {}));
    track(subscribeToTable(TABLE_A, { eq: [{ row: "status" }, "open"] }, () => {}));
    track(subscribeToTable(TABLE_B, null, () => {}));

    expect(MockWebSocket.instances).toHaveLength(2);
  });

  it("does not reuse a socket for a different filter until the old one is confirmed gone", () => {
    const stop = subscribeToTable(TABLE_A, null, () => {});
    const socket = MockWebSocket.instances[0];
    socket.emit("open", {});
    stop();

    track(subscribeToTable(TABLE_A, { eq: [{ row: "status" }, "open"] }, () => {}));
    expect(MockWebSocket.instances).toHaveLength(2);

    receive(socket, { type: "unsubscribed", channel: `table:${TABLE_A}` });
    track(subscribeToTable(TABLE_A, { eq: [{ row: "status" }, "closed"] }, () => {}));
    expect(MockWebSocket.instances).toHaveLength(2);
  });

  it("keeps one file subscription per location on a socket", () => {
    track(subscribeToFiles("workspace", "a/", null, () => {}));
    track(subscribeToFiles("workspace", "b/", null, () => {}));
    track(subscribeToFiles("uploads", "a/", null, () => {}));

    expect(MockWebSocket.instances).toHaveLength(2);
  });

  it("resubscribes every live channel after a transient close", () => {
    const tableRecovered = vi.fn();
    const executionEvents: unknown[] = [];
    track(subscribeToTable(TABLE_A, null, () => {}, tableRecovered));
    track(subscribeToExecution("e1", (event) => executionEvents.push(event)));
    const first = MockWebSocket.instances[0];
    first.emit("open", {});
    receive(first, { type: "subscribed", channel: `table:${TABLE_A}` });
    receive(first, { type: "subscribed", channel: "execution:e1" });

    first.emit("close", { code: 1012 });
    vi.advanceTimersByTime(500);
    const second = MockWebSocket.instances[1];
    second.emit("open", {});
    expect(frames(second).map((frame) => (frame.channels as { name: string }[])[0].name)).toEqual([
      `table:${TABLE_A}`,
      "execution:e1",
    ]);

    receive(second, { type: "subscribed", channel: `table:${TABLE_A}` });
    expect(tableRecovered).toHaveBeenCalledTimes(1);
    receive(second, { type: "subscribed", channel: "execution:e1" });
    expect(executionEvents).toEqual([{ type: "ready" }, { type: "ready" }]);
    expect(MockWebSocket.instances).toHaveLength(2);
  });

  it("keeps an idle socket open briefly for the next subscription, then closes it", () => {
    const stop = subscribeToTable(TABLE_A, null, () => {});
    const socket = MockWebSocket.instances[0];
    const close = vi.spyOn(socket, "close");
    socket.emit("open", {});
    stop();

    vi.advanceTimersByTime(SHARED_SOCKET_IDLE_MS - 1);
    track(subscribeToExecution("e1", () => {}))();
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(close).not.toHaveBeenCalled();

    vi.advanceTimersByTime(SHARED_SOCKET_IDLE_MS);
    expect(close).toHaveBeenCalledOnce();
    track(subscribeToExecution("e2", () => {}));
    expect(MockWebSocket.instances).toHaveLength(2);
  });

  it("opens a held socket before the subscription that will use it", () => {
    const release = holdSharedSocket();
    const socket = MockWebSocket.instances[0];
    socket.emit("open", {});

    track(subscribeToExecution("e1", () => {}));
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(frames(socket)).toEqual([{ type: "subscribe", channels: [{ name: "execution:e1" }] }]);
    release();
  });

  it("gives a table addressed by name a dedicated socket", () => {
    track(subscribeToTable(TABLE_A, null, () => {}));
    track(subscribeToTable("customers", null, () => {}));

    expect(MockWebSocket.instances).toHaveLength(2);
  });
});

describe("buildWsUrl", () => {
  let restore: (() => void) | null = null;

  afterEach(() => {
    restore?.();
    restore = null;
  });

  it("targets the transport baseUrl with token auth (npm-dev / solution start)", () => {
    restore = setBifrostTransport({
      baseUrl: "https://remote.example",
      token: "tok",
    });
    expect(buildWsUrl()).toBe("wss://remote.example/ws/connect?token=tok");
  });

  it("defaults to the window origin with NO token param (v1 inline, cookie auth)", () => {
    const url = new URL(buildWsUrl());
    const origin = new URL(window.location.href);
		expect(url.protocol).toBe(
			origin.protocol === "https:" ? "wss:" : "ws:",
		);
    expect(url.host).toBe(origin.host);
    expect(url.pathname).toBe("/ws/connect");
    expect(url.searchParams.has("token")).toBe(false);
  });

	it("keeps a same-origin provider token out of the websocket URL", () => {
		restore = setBifrostTransport({ baseUrl: "", token: "browser-token" });
		expect(new URL(buildWsUrl()).searchParams.has("token")).toBe(false);
	});

	it("uses the frame cookie for same-origin embedded Apps", () => {
		vi.stubGlobal("__BIFROST_PLATFORM_AUTH_V1__", { getFrameSessionId: () => "frame-session" });
		restore = setBifrostTransport({ baseUrl: window.location.origin, token: "frame-token" });
		const url = new URL(buildWsUrl());
		expect(url.searchParams.get("frame")).toBe("frame-session");
		expect(url.searchParams.has("token")).toBe(false);
	});

  it("maps an http baseUrl to the ws: scheme", () => {
    restore = setBifrostTransport({
      baseUrl: "http://localhost:8000",
      token: "t2",
    });
    expect(buildWsUrl()).toBe("ws://localhost:8000/ws/connect?token=t2");
  });

	it("reads the live token each time a websocket reconnect URL is built", () => {
		let token = "t-old";
		restore = setBifrostTransport({
			baseUrl: "https://remote.example",
			token: "bootstrap-token",
			getToken: () => token,
		});

		expect(buildWsUrl()).toBe(
			"wss://remote.example/ws/connect?token=t-old",
		);
		token = "t-new";
		expect(buildWsUrl()).toBe(
			"wss://remote.example/ws/connect?token=t-new",
		);
	});
});
