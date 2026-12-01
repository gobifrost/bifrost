import type { components } from "@/lib/v1";
import { getBifrostTransport, getPlatformAuth } from "./transport";

type Expr = components["schemas"]["Expr"];

export type TableChangeMessage =
  | {
      type: "document_change";
      table_id?: string;
      action?: "insert" | "update" | "delete";
      row?: Record<string, unknown> | null;
      row_id?: string | null;
      channel?: string;
    }
  | { type: "table_invalidated"; table_id: string }
  | { type: "subscription_revoked"; channel: string }
  | {
      type: "error";
      channel?: string;
      // Server sends these when a subscribe is rejected (table not found /
      // policy missing / access denied). See `_authorize_table_subscribe` in
      // api/src/routers/websocket.py.
      message: string;
    };

export type FileChangeMessage =
  | {
      type: "file_change";
      path?: string;
      action?: "write" | "delete" | "rename" | "upload";
      channel?: string;
    }
  | { type: "subscription_revoked"; channel: string }
  | { type: "error"; channel?: string; message: string };

/**
 * Build the `/ws/connect` URL through the installed transport. With a
 * provider transport (npm-dev / `solution start` — possibly cross-origin),
 * the socket must target the transport's baseUrl, and since `WebSocket`
 * cannot send an Authorization header, auth rides as a `token` query param
 * (accepted by the server's ws auth). The same-origin default (v1 inline
 * apps) keeps cookie auth and sends no token.
 */
export function buildWsUrl(): string {
  const t = getBifrostTransport();
  const base = t.baseUrl ? new URL(t.baseUrl) : new URL(window.location.href);
  const proto = base.protocol === "https:" ? "wss:" : "ws:";
  const url = new URL("/ws/connect", `${proto}//${base.host}`);
	const token = t.getToken?.() ?? t.token;
	// A same-origin app uses the browser's session cookie. Only a configured
	// provider transport needs its bearer in the WebSocket URL because the
	// browser API cannot attach Authorization to a cross-origin handshake.
	const frameSession = base.origin === window.location.origin
		? getPlatformAuth()?.getFrameSessionId?.()
		: null;
	if (frameSession) {
		url.searchParams.set("frame", frameSession);
	} else if (t.baseUrl && token) {
		url.searchParams.set("token", token);
	}
  return url.toString();
}

const NON_RETRYABLE_CLOSE_CODES = new Set([4001, 4003]);
const RECONNECT_BASE_DELAY_MS = 500;
const RECONNECT_MAX_DELAY_MS = 30_000;
/**
 * How long a shared socket stays open after its last subscription ends.
 * Covers effect re-runs (page or filter changes, StrictMode remounts) and
 * back-to-back workflow runs without a new handshake each time.
 */
export const SHARED_SOCKET_IDLE_MS = 10_000;

type SubscriptionMessage = Record<string, unknown>;

interface ReconnectingSubscriptionOptions {
  channel: string;
  subscribeFrame: Record<string, unknown>;
  onMessage: (message: SubscriptionMessage) => boolean | void;
  onReconnect?: () => void;
  onSocketDown?: () => void;
  /**
   * Server-side subscription slot on one socket. The server keeps a single
   * subscription per slot and connection, so subscriptions that share a slot
   * but send different frames are placed on different sockets. Defaults to
   * the channel.
   */
  slot?: string;
  /**
   * Use a dedicated socket that delivers every inbound frame to this
   * subscription. Required when the server acknowledges or tags frames with a
   * name the caller cannot predict (for example a table subscribed by name).
   */
  exclusive?: boolean;
}

interface Listener {
  onMessage: (message: SubscriptionMessage) => boolean | void;
  onReconnect?: () => void;
  onSocketDown?: () => void;
  stopped: boolean;
  acknowledged: boolean;
  interrupted: boolean;
  stop: () => void;
}

interface ServerSubscription {
  channel: string;
  slot: string;
  identity: string;
  frame: string;
  acknowledged: boolean;
  listeners: Set<Listener>;
}

/**
 * One WebSocket carrying any number of channel subscriptions for the current
 * transport. Subscriptions are reference counted per channel: the first
 * listener sends `subscribe`, the last one sends `unsubscribe`. Inbound frames
 * are routed by `channel`, `executionId`, or `table_id`. On a transient close
 * the lane reconnects with backoff and resubscribes every live channel.
 */
class SocketLane {
  socket: WebSocket | null = null;
  open = false;
  closed = false;
  holds = 0;
  readonly subscriptions = new Map<string, ServerSubscription>();
  /** Unsubscribed on this socket but not yet confirmed by the server. */
  readonly draining = new Map<string, { slot: string; identity: string }>();
  private reconnectAttempt = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private idleTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(
    readonly transport: object,
    readonly exclusive: boolean,
  ) {
    this.connect();
  }

  accepts(slot: string, identity: string): boolean {
    if (this.closed || this.exclusive) return false;
    for (const sub of this.subscriptions.values()) {
      if (sub.slot === slot && sub.identity !== identity) return false;
    }
    for (const pending of this.draining.values()) {
      if (pending.slot === slot && pending.identity !== identity) return false;
    }
    return true;
  }

  add(
    channel: string,
    slot: string,
    frame: Record<string, unknown>,
    listener: Listener,
  ): void {
    this.cancelIdle();
    const identity = JSON.stringify(frame);
    let sub = this.subscriptions.get(channel);
    if (!sub) {
      sub = {
        channel,
        slot,
        identity,
        frame: identity,
        acknowledged: false,
        listeners: new Set(),
      };
      this.subscriptions.set(channel, sub);
      this.draining.delete(channel);
      if (this.open) this.socket?.send(sub.frame);
    }
    sub.listeners.add(listener);
    if (sub.acknowledged) {
      // The server already confirmed this channel on the live socket; give the
      // late listener the same acknowledgement an initial subscriber receives.
      const joined = sub;
      queueMicrotask(() => {
        if (
          !listener.stopped &&
          joined.acknowledged &&
          joined.listeners.has(listener)
        ) {
          this.acknowledge(listener, { type: "subscribed", channel });
        }
      });
    }
  }

  remove(channel: string, listener: Listener): void {
    const sub = this.subscriptions.get(channel);
    if (!sub || !sub.listeners.delete(listener)) return;
    if (sub.listeners.size === 0) {
      this.subscriptions.delete(channel);
      if (this.exclusive) {
        this.close();
        return;
      }
      if (this.open && this.socket) {
        this.socket.send(JSON.stringify({ type: "unsubscribe", channel }));
        this.draining.set(channel, { slot: sub.slot, identity: sub.identity });
      }
    }
    this.releaseIfIdle();
  }

  hold(): () => void {
    this.cancelIdle();
    this.holds += 1;
    let released = false;
    return () => {
      if (released) return;
      released = true;
      this.holds -= 1;
      this.releaseIfIdle();
    };
  }

  private releaseIfIdle(): void {
    if (this.closed || this.subscriptions.size > 0 || this.holds > 0) return;
    if (this.exclusive) {
      this.close();
      return;
    }
    if (this.idleTimer) return;
    this.idleTimer = setTimeout(() => {
      this.idleTimer = null;
      if (this.subscriptions.size === 0 && this.holds === 0) this.close();
    }, SHARED_SOCKET_IDLE_MS);
  }

  private cancelIdle(): void {
    if (this.idleTimer) clearTimeout(this.idleTimer);
    this.idleTimer = null;
  }

  private close(): void {
    if (this.closed) return;
    this.closed = true;
    this.cancelIdle();
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = null;
    forgetLane(this);
    const socket = this.socket;
    this.socket = null;
    this.open = false;
    socket?.close();
  }

  /** Authentication or policy refusal: nothing on this lane may retry. */
  private fail(): void {
    this.closed = true;
    this.cancelIdle();
    forgetLane(this);
  }

  private allListeners(): Listener[] {
    const all: Listener[] = [];
    for (const sub of this.subscriptions.values()) all.push(...sub.listeners);
    return all;
  }

  private notifySocketDown(): void {
    for (const listener of this.allListeners()) {
      if (listener.stopped || listener.interrupted) continue;
      listener.interrupted = true;
      listener.onSocketDown?.();
    }
  }

  private acknowledge(listener: Listener, message: SubscriptionMessage): void {
    const reconnected = listener.acknowledged || listener.interrupted;
    listener.acknowledged = true;
    listener.interrupted = false;
    if (reconnected) listener.onReconnect?.();
    this.deliver(listener, message);
  }

  private deliver(listener: Listener, message: SubscriptionMessage): void {
    if (listener.stopped) return;
    if (listener.onMessage(message) === false) listener.stop();
  }

  private route(message: SubscriptionMessage): ServerSubscription[] {
    if (this.exclusive) return [...this.subscriptions.values()];
    let channel: string | null = null;
    if (typeof message.channel === "string") channel = message.channel;
    else if (typeof message.executionId === "string") {
      channel = `execution:${message.executionId}`;
    } else if (typeof message.table_id === "string") {
      channel = `table:${message.table_id}`;
    }
    if (channel !== null) {
      const sub = this.subscriptions.get(channel);
      return sub ? [sub] : [];
    }
    if (message.type === "error") {
      // A channel-less error answers a frame the server could not parse; only
      // subscriptions still waiting for their acknowledgement can own it.
      return [...this.subscriptions.values()].filter((sub) => !sub.acknowledged);
    }
    return [];
  }

  private handleMessage(message: SubscriptionMessage): void {
    if (message.type === "unsubscribed" && typeof message.channel === "string") {
      this.draining.delete(message.channel);
    }
    for (const sub of this.route(message)) {
      const isAck =
        message.type === "subscribed" && message.channel === sub.channel;
      if (isAck) {
        sub.acknowledged = true;
        this.reconnectAttempt = 0;
      }
      for (const listener of [...sub.listeners]) {
        if (isAck) this.acknowledge(listener, message);
        else this.deliver(listener, message);
      }
    }
  }

  private connect(): void {
    if (this.closed) return;
    const current = new WebSocket(buildWsUrl());
    this.socket = current;
    this.open = false;
    this.draining.clear();

    current.addEventListener("open", () => {
      if (current !== this.socket) return;
      this.open = true;
      for (const sub of this.subscriptions.values()) current.send(sub.frame);
    });

    current.addEventListener("message", (event) => {
      if (current !== this.socket) return;
      let message: SubscriptionMessage;
      try {
        message = JSON.parse(event.data) as SubscriptionMessage;
      } catch {
        return;
      }
      this.handleMessage(message);
    });

    current.addEventListener("error", () => {
      if (this.closed || current !== this.socket) return;
      this.notifySocketDown();
    });

    current.addEventListener("close", (event) => {
      if (this.closed || current !== this.socket) return;
      this.socket = null;
      this.open = false;
      for (const sub of this.subscriptions.values()) sub.acknowledged = false;
      this.notifySocketDown();

      if (this.subscriptions.size === 0 && this.holds === 0) {
        this.close();
        return;
      }

      if (NON_RETRYABLE_CLOSE_CODES.has(event.code)) {
        if (event.code === 4001) {
          const auth = getPlatformAuth();
          if (auth?.canRefreshAccessToken()) {
            void (async () => {
              const refreshed = await auth.refreshAccessToken();
              if (this.closed) return;
              if (!refreshed) {
                this.fail();
                auth.handleAuthenticationFailure();
                return;
              }
              this.connect();
            })();
            return;
          }
        }
        console.warn("[bifrost-sdk] realtime connection closed", event.code);
        this.fail();
        return;
      }

      const baseDelay = Math.min(
        RECONNECT_BASE_DELAY_MS * 2 ** this.reconnectAttempt,
        RECONNECT_MAX_DELAY_MS,
      );
      this.reconnectAttempt += 1;
      const delay = Math.min(
        Math.round(baseDelay * (0.75 + Math.random() * 0.5)),
        RECONNECT_MAX_DELAY_MS,
      );
      this.reconnectTimer = setTimeout(() => {
        this.reconnectTimer = null;
        this.connect();
      }, delay);
    });
  }
}

const lanes: SocketLane[] = [];

function forgetLane(lane: SocketLane): void {
  const index = lanes.indexOf(lane);
  if (index >= 0) lanes.splice(index, 1);
}

function laneFor(slot: string, identity: string): SocketLane {
  const transport = getBifrostTransport();
  const candidates = lanes.filter(
    (lane) => lane.transport === transport && lane.accepts(slot, identity),
  );
  const existing =
    candidates.find((lane) => lane.open) ?? candidates[0] ?? null;
  if (existing) return existing;
  const lane = new SocketLane(transport, false);
  lanes.push(lane);
  return lane;
}

/**
 * Keep the shared realtime socket open (opening it if needed) until the
 * returned release function runs. Lets a caller overlap the WebSocket
 * handshake with work that will produce a channel to subscribe to, such as
 * starting a workflow run.
 */
export function holdSharedSocket(): () => void {
  const transport = getBifrostTransport();
  const lane =
    lanes.find((l) => l.transport === transport && !l.closed && !l.exclusive && l.open) ??
    lanes.find((l) => l.transport === transport && !l.closed && !l.exclusive) ??
    (() => {
      const created = new SocketLane(transport, false);
      lanes.push(created);
      return created;
    })();
  return lane.hold();
}

/**
 * Keep one logical subscription alive across transient WebSocket closures.
 * Subscriptions share one reference-counted socket per transport where the
 * server protocol allows it. A connection only counts as restored after the
 * server acknowledges the channel, so callers can safely refresh snapshots
 * without racing the subscribe handshake. Authentication/policy close codes
 * are terminal.
 */
export function createReconnectingSubscription({
  channel,
  subscribeFrame,
  onMessage,
  onReconnect,
  onSocketDown,
  slot = channel,
  exclusive = false,
}: ReconnectingSubscriptionOptions): () => void {
  let lane: SocketLane;
  if (exclusive) {
    lane = new SocketLane(getBifrostTransport(), true);
    lanes.push(lane);
  } else {
    lane = laneFor(slot, JSON.stringify(subscribeFrame));
  }
  const listener: Listener = {
    onMessage,
    onReconnect,
    onSocketDown,
    stopped: false,
    acknowledged: false,
    interrupted: false,
    stop: () => {
      if (listener.stopped) return;
      listener.stopped = true;
      lane.remove(channel, listener);
    },
  };
  lane.add(channel, slot, subscribeFrame, listener);
  return listener.stop;
}

// The server tags table frames with the canonical lowercase UUID.
const CANONICAL_TABLE_ID =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function subscribeToTable(
  tableId: string,
  filter: Expr | null,
  onEvent: (evt: TableChangeMessage) => void,
  onReconnect?: () => void,
): () => void {
  const channelName = `table:${tableId}`;
  const channel: { name: string; filter?: Expr } = { name: channelName };
  if (filter !== null) channel.filter = filter;

  return createReconnectingSubscription({
    channel: channelName,
    subscribeFrame: { type: "subscribe", channels: [channel] },
    // The server keeps one filter per table on a connection, so the channel
    // is also the slot. It acknowledges a name-addressed table under its
    // canonical UUID channel, which only a dedicated socket can attribute.
    exclusive: !CANONICAL_TABLE_ID.test(tableId),
    onReconnect,
    onMessage: (message) => {
      onEvent(message as TableChangeMessage);
      return !(
				message.type === "error" ||
				message.type === "subscription_revoked"
      );
    },
  });
}

export function subscribeToFiles(
  location: string,
  prefix: string,
  scope: string | null | undefined,
  onEvent: (evt: FileChangeMessage) => void,
  onReconnect?: () => void,
): () => void {
  const channel = `files:${location}:${prefix}`;
  return createReconnectingSubscription({
    channel,
    subscribeFrame: {
      type: "subscribe",
      channels: [{ name: channel, scope: scope ?? undefined }],
    },
    // Unsubscribing one prefix detaches the socket from that location's
    // shared server channel, so a socket carries one file subscription per
    // location.
    slot: `files:${location}`,
    onReconnect,
    onMessage: (message) => {
      onEvent(message as FileChangeMessage);
      return !(
				message.type === "error" ||
				message.type === "subscription_revoked"
      );
    },
  });
}
