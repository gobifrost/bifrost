/**
 * Chat Store - Zustand state management for chat conversations
 *
 * Manages:
 * - Active conversation and agent selection
 * - Messages for conversations (cached locally)
 * - Streaming state for real-time responses
 */

import { create } from "zustand";
import type { components } from "@/lib/v1";

import type { ToolExecutionState } from "@/components/chat/ToolExecutionCard";
import type { SystemEvent } from "@/components/chat/ChatSystemEvent";
import type { TodoItem } from "@/services/websocket";
import {
	applyChatStreamEnvelope,
	applyChatStreamEnvelopes,
	hydrateChatProjection,
	makeEmptyChatProjection,
	stageOptimisticUserTurn,
	type ChatProjection,
	type ChatProjectionSnapshot,
	type ChatStreamEnvelope,
	type StageOptimisticUserTurnInput,
} from "@/lib/chat-runtime";

// Use generated types from API
type ConversationSummary = components["schemas"]["ConversationSummary"];
type MessagePublic = components["schemas"]["MessagePublic"];

interface ChatState {
	// Active selections
	activeConversationId: string | null;
	activeAgentId: string | null;

	// Cached conversations (for quick display)
	conversations: ConversationSummary[];

	// Messages per conversation (cached locally)
	messagesByConversation: Record<string, MessagePublic[]>;
	projectionsByConversation: Record<string, ChatProjection>;

	// System events per conversation (agent switches, errors, etc.)
	systemEventsByConversation: Record<string, SystemEvent[]>;

	// Persisted tool executions per conversation (keyed by tool_call_id)
	// This allows us to show execution details after streaming completes
	toolExecutionsByConversation: Record<
		string,
		Record<string, ToolExecutionState>
	>;

	// IDs already added per conversation (prevents duplicate messages)
	processedIdsByConversation: Record<string, Set<string>>;

	// Streaming state
	isStreaming: boolean;

	// Todo list from agent tools (e.g., TodoWrite tool)
	todos: TodoItem[];

	/** Currently streaming message ID per conversation */
	streamingMessageIds: Record<string, string | null>;
}

interface ChatActions {
	// Selection actions
	setActiveConversation: (conversationId: string | null) => void;
	setActiveAgent: (agentId: string | null) => void;

	// Data actions
	addConversation: (conversation: ConversationSummary) => void;
	removeConversation: (conversationId: string) => void;

	// Message actions
	setMessages: (conversationId: string, messages: MessagePublic[]) => void;
	hydrateConversationProjection: (
		conversationId: string,
		snapshot: ChatProjectionSnapshot,
		events?: ChatStreamEnvelope[],
	) => void;
	stageOptimisticUserTurn: (
		conversationId: string,
		input: StageOptimisticUserTurnInput,
	) => void;
	applyChatRunEvent: (
		conversationId: string,
		event: ChatStreamEnvelope,
	) => void;
	applyChatRunEvents: (
		conversationId: string,
		events: ChatStreamEnvelope[],
	) => void;
	addMessage: (conversationId: string, message: MessagePublic) => void;

	// Tool execution persistence actions
	saveToolExecutions: (
		conversationId: string,
		toolExecutions: Record<string, ToolExecutionState>,
	) => void;
	getToolExecution: (
		conversationId: string,
		toolCallId: string,
	) => ToolExecutionState | undefined;

	// Streaming actions
	setStreamError: (error: string) => void;

	// Todo list actions
	setTodos: (todos: TodoItem[]) => void;
	clearTodos: () => void;
}

type ChatStore = ChatState & ChatActions;

const initialState: ChatState = {
	activeConversationId: null,
	activeAgentId: null,
	conversations: [],
	systemEventsByConversation: {},
	toolExecutionsByConversation: {},
	processedIdsByConversation: {},
	messagesByConversation: {},
	projectionsByConversation: {},
	isStreaming: false,
	todos: [],
	streamingMessageIds: {},
};

function systemEventsFromProjection(
	projection: ChatProjection,
): SystemEvent[] {
	return projection.system_events.map((event) => {
		if (event.type === "agent_switch") {
			return {
				id: event.id,
				type: "agent_switch",
				timestamp: event.timestamp,
				turnId: event.turn_id ?? undefined,
				agentName: event.agent_name,
				agentId: event.agent_id,
				reason: event.reason === "@mention" ? "@mention" : "routed",
			};
		}
		if (event.type === "error") {
			return {
				id: event.id,
				type: "error",
				timestamp: event.timestamp,
				turnId: event.turn_id ?? undefined,
				error: event.error,
			};
		}
		return {
			id: event.id,
			type: "info",
			timestamp: event.timestamp,
			turnId: event.turn_id ?? undefined,
			message: event.warning.message,
		};
	});
}

function projectionPatch(
	state: ChatState,
	conversationId: string,
	projection: ChatProjection,
): Partial<ChatState> {
	const activeRunId = projection.active_run_id;
	return {
		projectionsByConversation: {
			...state.projectionsByConversation,
			[conversationId]: projection,
		},
		messagesByConversation: {
			...state.messagesByConversation,
			[conversationId]: projection.messages,
		},
		systemEventsByConversation: {
			...state.systemEventsByConversation,
			[conversationId]: systemEventsFromProjection(projection),
		},
		streamingMessageIds: {
			...state.streamingMessageIds,
			[conversationId]: activeRunId
				? (projection.runs[activeRunId]?.streaming_message_id ?? null)
				: null,
		},
		isStreaming: Boolean(activeRunId),
	};
}

export const useChatStore = create<ChatStore>((set, get) => ({
	...initialState,

	// Selection actions
	setActiveConversation: (conversationId) => {
		const previousConversationId = get().activeConversationId;
		set({ activeConversationId: conversationId });

		// Route synchronization can select the conversation that was just
		// created after its first message has already started streaming. Only a
		// genuine switch should clear the conversation-scoped activity state.
		if (
			previousConversationId !== null &&
			previousConversationId !== conversationId &&
			get().isStreaming
		) {
			set({
				isStreaming: false,
			});
		}
	},

	setActiveAgent: (agentId) => {
		set({ activeAgentId: agentId });
	},

	// Data actions
	addConversation: (conversation) => {
		set((state) => ({
			conversations: [conversation, ...state.conversations],
		}));
	},

	removeConversation: (conversationId) => {
		set((state) => {
			const { [conversationId]: _, ...remainingMessages } =
				state.messagesByConversation;
			const { [conversationId]: _projection, ...remainingProjections } =
				state.projectionsByConversation;
			const { [conversationId]: _events, ...remainingEvents } =
				state.systemEventsByConversation;
			const { [conversationId]: _tools, ...remainingTools } =
				state.toolExecutionsByConversation;
			const { [conversationId]: _processed, ...remainingProcessedIds } =
				state.processedIdsByConversation;
			const { [conversationId]: _streaming, ...remainingStreamingIds } =
				state.streamingMessageIds;
			const wasActive =
				state.activeConversationId === conversationId;
			return {
				conversations: state.conversations.filter(
					(c) => c.id !== conversationId,
				),
				messagesByConversation: remainingMessages,
				projectionsByConversation: remainingProjections,
				systemEventsByConversation: remainingEvents,
				toolExecutionsByConversation: remainingTools,
				processedIdsByConversation: remainingProcessedIds,
				streamingMessageIds: remainingStreamingIds,
				// Clear active if this was selected
				activeConversationId: wasActive
					? null
					: state.activeConversationId,
				// Reset streaming and todos if this was the active conversation
				...(wasActive && {
					isStreaming: false,
					todos: [],
				}),
			};
		});
	},

	// Message actions
	setMessages: (conversationId, messages) => {
		set((state) => {
			// Deduplicate by ID - keep first occurrence
			const seen = new Set<string>();
			const deduped = messages.filter((m) => {
				if (seen.has(m.id)) return false;
				seen.add(m.id);
				return true;
			});

			return {
				messagesByConversation: {
					...state.messagesByConversation,
					[conversationId]: deduped,
				},
				projectionsByConversation: {
					...state.projectionsByConversation,
					[conversationId]: hydrateChatProjection(
						state.projectionsByConversation[conversationId] ??
							makeEmptyChatProjection(conversationId),
						{
							conversation_id: conversationId,
							messages: deduped,
						},
					),
				},
				processedIdsByConversation: {
					...state.processedIdsByConversation,
					[conversationId]: seen,
				},
			};
		});
	},

	hydrateConversationProjection: (conversationId, snapshot, events = []) => {
		set((state) => {
			let projection = hydrateChatProjection(
				state.projectionsByConversation[conversationId] ??
					makeEmptyChatProjection(conversationId),
				{
					...snapshot,
					conversation_id: snapshot.conversation_id ?? conversationId,
					// Replay determines the live run state. Re-apply the snapshot below
					// so its durable terminal status wins if event retention expired.
					runs: undefined,
					active_run_id: undefined,
				},
			);
			projection = applyChatStreamEnvelopes(projection, events);
			projection = hydrateChatProjection(projection, {
				...snapshot,
				conversation_id: snapshot.conversation_id ?? conversationId,
			});
			return projectionPatch(state, conversationId, projection);
		});
	},

	stageOptimisticUserTurn: (conversationId, input) => {
		set((state) => {
			const projection = stageOptimisticUserTurn(
				state.projectionsByConversation[conversationId] ??
					makeEmptyChatProjection(conversationId),
				{ ...input, conversation_id: input.conversation_id ?? conversationId },
			);
			return {
				projectionsByConversation: {
					...state.projectionsByConversation,
					[conversationId]: projection,
				},
				messagesByConversation: {
					...state.messagesByConversation,
					[conversationId]: projection.messages,
				},
				streamingMessageIds: {
					...state.streamingMessageIds,
					[conversationId]: null,
				},
				isStreaming: true,
			};
		});
	},

	applyChatRunEvent: (conversationId, event) => {
		set((state) => {
			const projection = applyChatStreamEnvelope(
				state.projectionsByConversation[conversationId] ??
					makeEmptyChatProjection(conversationId),
				event,
			);
			return projectionPatch(state, conversationId, projection);
		});
	},

	applyChatRunEvents: (conversationId, events) => {
		if (events.length === 0) return;
		set((state) => {
			const projection = applyChatStreamEnvelopes(
				state.projectionsByConversation[conversationId] ??
					makeEmptyChatProjection(conversationId),
				events,
			);
			return projectionPatch(state, conversationId, projection);
		});
	},

	addMessage: (conversationId, message) => {
		set((state) => {
			const existing = state.messagesByConversation[conversationId] || [];
			const processedIds = state.processedIdsByConversation[conversationId];

			if (
				processedIds?.has(message.id) ||
				existing.some((m) => m.id === message.id)
			) {
				return {};
			}

			return {
				messagesByConversation: {
					...state.messagesByConversation,
					[conversationId]: [...existing, message],
				},
				processedIdsByConversation: {
					...state.processedIdsByConversation,
					[conversationId]: new Set(processedIds).add(message.id),
				},
			};
		});
	},

	// Tool execution persistence actions
	saveToolExecutions: (conversationId, toolExecutions) => {
		set((state) => ({
			toolExecutionsByConversation: {
				...state.toolExecutionsByConversation,
				[conversationId]: {
					...(state.toolExecutionsByConversation[conversationId] ||
						{}),
					...toolExecutions,
				},
			},
		}));
	},

	getToolExecution: (conversationId, toolCallId) => {
		return get().toolExecutionsByConversation[conversationId]?.[toolCallId];
	},

	// Streaming actions
	setStreamError: (_error) => {
		set({ isStreaming: false });
	},

	// Todo list actions
	setTodos: (todos) => {
		set({ todos });
	},

	clearTodos: () => {
		set({ todos: [] });
	},
}));

export const useTodos = () => useChatStore((state) => state.todos);
