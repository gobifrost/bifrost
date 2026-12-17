/**
 * ChatWindow Component
 *
 * Main chat message display area with auto-scroll.
 * Shows messages for the active conversation.
 */

import { useEffect, useRef, useMemo, useState, useCallback } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { Bot, MessageSquare } from "lucide-react";
import { MessageHistoryError } from "./MessageHistoryError";
import { RoutineConfirmation } from "./RoutineConfirmation";
import { ChatMessage } from "./ChatMessage";
import { ChatAttachmentList } from "./ChatAttachmentList";
import { ChatInput } from "./ChatInput";
import { ToolExecutionCard } from "./ToolExecutionCard";
import { ToolExecutionBadge } from "./ToolExecutionBadge";
import { ToolExecutionGroup } from "./ToolExecutionGroup";
import { ChatSystemEvent, type SystemEvent } from "./ChatSystemEvent";
import { ChatSpecialistActivity } from "./ChatSpecialistActivity";
import { ChatRunActivity, getActiveRunLabel } from "./ChatRunActivity";
import { NeedsReauthCard, extractNeedsReauth, type NeedsReauthMetadata } from "./NeedsReauthCard";
import { TodoList } from "./TodoList";
import { useChatStore, useTodos } from "@/stores/chatStore";
import {
	useChatModelProfiles,
	useCreateConversation,
	getMessages,
	useMessages,
} from "@/hooks/useChat";
import { useChatStream } from "@/hooks/useChatStream";
import { useAuthorization } from "@/services/authorization";
import { Skeleton } from "@/components/ui/skeleton";
import type { components } from "@/lib/v1";
import { generateMessageId } from "@/lib/chat-utils";
import type { ChatRuntimeMessage } from "@/lib/chat-runtime";
import {
	deleteUnboundChatAttachment,
	uploadChatAttachments,
	type AttachmentPublic,
} from "@/services/chatAttachments";
import type { ChatModelProfileId } from "@/services/chatModels";

type MessagePublic = components["schemas"]["MessagePublic"];

const MESSAGE_ANCHOR_PREFIX = "#chat-message-";

function messageIdFromHash(hash: string): string | null {
	if (!hash.startsWith(MESSAGE_ANCHOR_PREFIX)) return null;
	const messageId = hash.slice(MESSAGE_ANCHOR_PREFIX.length);
	return messageId || null;
}

// Stable empty array to prevent re-render loops in Zustand selectors
const EMPTY_MESSAGES: MessagePublic[] = [];
const EMPTY_EVENTS: SystemEvent[] = [];

type TimelineItem =
	| { type: "message"; data: MessagePublic; timestamp: string }
	| { type: "tool_group"; data: MessagePublic[]; timestamp: string }
	| { type: "event"; data: SystemEvent; timestamp: string }
	| { type: "subagent"; data: NonNullable<MessagePublic["subagent"]>; message: MessagePublic; timestamp: string };

interface ConversationTurn {
	user: TimelineItem;
	activity: TimelineItem[];
}

/** Helper component to render a message with its tool execution cards */
interface MessageWithToolCardsProps {
	message: MessagePublic;
	/** Map of tool_call_id -> tool result message (for getting execution_id) */
	toolResultMessages: Map<string, MessagePublic>;
	/** Map of tool_call_id -> tool call message (its recorded outcome) */
	toolCallMessages: Map<string, MessagePublic>;
	/** Conversation ID for retrieving saved tool execution state */
	conversationId: string;
	isStreaming?: boolean;
}

function MessageWithToolCards({
	message,
	toolResultMessages,
	toolCallMessages,
	conversationId,
	isStreaming,
}: MessageWithToolCardsProps) {
	// Get saved tool executions for this conversation
	const getToolExecution = useChatStore((state) => state.getToolExecution);

	// Check if this message has tool calls
	const hasToolCalls = message.tool_calls && message.tool_calls.length > 0;
	if (!hasToolCalls) {
		return <ChatMessage message={message} isStreaming={isStreaming} />;
	}

	// Determine if these are SDK tools (no workflow execution) or workflow tools
	// SDK tools don't have execution_id that maps to workflow executions
	const toolsInfo = message.tool_calls!.map((tc) => {
		const resultMsg = toolResultMessages.get(tc.id);
		const executionId =
			(resultMsg as { execution_id?: string | null } | undefined)
				?.execution_id ?? undefined;
		const savedExecution = getToolExecution(conversationId, tc.id);

		// SDK tool if: no execution_id OR we have saved streaming state
		// (saved state means it came from streaming, not workflow execution)
		const isSDKTool = !executionId || !!savedExecution;

		return { tc, resultMsg, executionId, savedExecution, isSDKTool };
	});

	// Check if all tools are SDK tools (use compact badges) or mixed/workflow (use cards)
	const allSDKTools = toolsInfo.every((t) => t.isSDKTool);

	return (
		<div className="space-y-1">
			{/* SDK Tools - compact badges with vertical connecting line */}
			{allSDKTools ? (
				<ToolExecutionGroup>
					{toolsInfo.map(({ tc, savedExecution, resultMsg }) => (
						<ToolExecutionBadge
							key={tc.id}
							toolCall={tc}
							status={
								savedExecution?.status ??
								(resultMsg ? "success" : "pending")
							}
							result={savedExecution?.result}
							error={savedExecution?.error}
							durationMs={savedExecution?.durationMs}
							logs={savedExecution?.logs}
						/>
					))}
				</ToolExecutionGroup>
			) : (
				/* Workflow Tools - full cards with vertical connecting line */
				<ToolExecutionGroup>
					<div className="space-y-2 w-full">
						{toolsInfo.map(
							({
								tc,
								executionId,
								savedExecution,
								resultMsg,
							}) => (
								<ToolExecutionCard
									key={tc.id}
									executionId={executionId}
									toolCall={tc}
									execution={savedExecution}
									hasResultMessage={!!resultMsg}
									toolCallMessage={toolCallMessages.get(
										tc.id,
									)}
								/>
							),
						)}
					</div>
				</ToolExecutionGroup>
			)}

			{/* Message text content (if any) */}
			{message.content && message.content.trim().length > 0 && (
				<ChatMessage
					message={message}
					isStreaming={isStreaming && !hasToolCalls}
				/>
			)}
		</div>
	);
}

interface ChatWindowProps {
	startContent?: React.ReactNode;
	newConversationSpaceId?: string | null;
	newConversationSpaceName?: string | null;
	conversationId: string | undefined;
	agentName?: string | null;
	textOnly?: boolean;
	readOnly?: boolean;
}

// Threshold in pixels - if within this distance from bottom, consider "at bottom"
const SCROLL_THRESHOLD = 100;

export function ChatWindow({
	startContent,
	newConversationSpaceId,
	newConversationSpaceName,
	conversationId,
	agentName,
	textOnly = false,
	readOnly = false,
}: ChatWindowProps) {
	const navigate = useNavigate();
	const { canAnywhere } = useAuthorization();
	const canOpenAgentRuns = canAnywhere("agents.readbasic");
	const { hash } = useLocation();
	// Restoring a turn can remount the linked message under the same hash.
	const focusedAnchor = useRef<HTMLElement | null>(null);
	const messagesEndRef = useRef<HTMLDivElement>(null);
	const containerRef = useRef<HTMLDivElement>(null);

	// Track if user is at bottom of scroll area (for smart auto-scroll)
	const [isAtBottom, setIsAtBottom] = useState(true);

	// Check if scrolled to bottom
	const checkIfAtBottom = useCallback(() => {
		const container = containerRef.current;
		if (!container) return true;
		const { scrollTop, scrollHeight, clientHeight } = container;
		return scrollHeight - scrollTop - clientHeight < SCROLL_THRESHOLD;
	}, []);

	// Handle scroll events to track user position
	const handleScroll = useCallback(() => {
		setIsAtBottom(checkIfAtBottom());
	}, [checkIfAtBottom]);

	// Get messages from API and local cache
	const {
		isLoading: isLoadingMessages,
		isError: messagesError,
		isFetching: fetchingMessages,
		refetch: refetchMessages,
	} = useMessages(conversationId);
	const localMessages = useChatStore(
		(state) =>
			(conversationId && state.messagesByConversation[conversationId]) ||
			EMPTY_MESSAGES,
	);
	const systemEvents = useChatStore(
		(state) =>
			(conversationId &&
				state.systemEventsByConversation[conversationId]) ||
			EMPTY_EVENTS,
	);
	const streamingMessageId = useChatStore((state) =>
		conversationId ? state.streamingMessageIds[conversationId] : null,
	);
	const contextUsage = useChatStore((state) =>
		conversationId
			? (state.projectionsByConversation[conversationId]?.context_usage ??
				null)
			: null,
	);
	const todos = useTodos();
	const setActiveConversation = useChatStore(
		(state) => state.setActiveConversation,
	);
	const setActiveAgent = useChatStore((state) => state.setActiveAgent);
	const setMessages = useChatStore((state) => state.setMessages);
	const getToolExecution = useChatStore((state) => state.getToolExecution);
	const createConversation = useCreateConversation();
	const { data: modelProfileData } = useChatModelProfiles();
	const [selectedModelProfileId, setSelectedModelProfileId] =
		useState<ChatModelProfileId | null>(null);
	const modelProfiles = modelProfileData?.profiles ?? [];
	const contextModelProfileId = modelProfiles.some(
		(profile) => profile.id === contextUsage?.model_profile_id,
	)
		? (contextUsage?.model_profile_id ?? null)
		: null;
	const effectiveModelProfileId = modelProfiles.some(
		(profile) => profile.id === selectedModelProfileId,
	)
		? selectedModelProfileId
		: (contextModelProfileId ??
			modelProfileData?.default_profile_id ??
			modelProfiles[0]?.id ??
			null);

	const previousConversationIdRef = useRef(conversationId);
	useEffect(() => {
		const previousConversationId = previousConversationIdRef.current;
		if (
			previousConversationId !== undefined &&
			previousConversationId !== conversationId
		) {
			setSelectedModelProfileId(null);
		}
		previousConversationIdRef.current = conversationId;
	}, [conversationId]);

	// Use WebSocket streaming
	const {
		sendMessage,
		isStreaming,
		stopStreaming,
		isRestoring,
		restoreError,
		retryRestore,
	} = useChatStream({
		conversationId,
		onError: (error) => {
			console.error("[ChatWindow] Stream error:", error);
		},
	});

	// The normalized projection is the only render source. Server snapshots and
	// realtime events are reconciled into it before reaching this component.
	const messages = localMessages;
	const anchorMessageId = messageIdFromHash(hash);
	const exhaustedAnchorWindows = useRef(new Set<string>());

	useEffect(() => {
		if (
			!conversationId ||
			!anchorMessageId ||
			messages.some((message) => message.id === anchorMessageId)
		) {
			return;
		}
		const oldestMessage = messages[0];
		if (!oldestMessage) return;

		const windowKey = `${conversationId}:${anchorMessageId}:${oldestMessage.sequence}`;
		if (exhaustedAnchorWindows.current.has(windowKey)) return;
		let cancelled = false;

		const loadOlderWindow = async () => {
			try {
				const olderMessages = await getMessages(conversationId, {
					beforeSequence: oldestMessage.sequence,
					limit: 200,
				});
				if (cancelled) return;
				exhaustedAnchorWindows.current.add(windowKey);
				if (olderMessages.length === 0) return;

				const byId = new Map(
					[...olderMessages, ...messages].map((message) => [
						message.id,
						message,
					]),
				);
				setMessages(
					conversationId,
					[...byId.values()].sort(
						(left, right) => left.sequence - right.sequence,
					),
				);
			} catch {
				// The normal history error surface is already responsible for retrying
				// failed Chat fetches. Keep a broken historical link from looping.
				exhaustedAnchorWindows.current.add(windowKey);
			}
		};

		void loadOlderWindow();
		return () => {
			cancelled = true;
		};
	}, [anchorMessageId, conversationId, messages, setMessages]);

	// Build a map of tool_call_id -> tool result message for reconstructing state
	const toolResultMessages = useMemo(() => {
		const map = new Map<string, MessagePublic>();
		for (const msg of messages) {
			// Tool result messages have tool_call_id set
			if (msg.tool_call_id) {
				map.set(msg.tool_call_id, msg);
			}
		}
		return map;
	}, [messages]);

	// Tool call messages keep the tool's outcome after run retention removes
	// the execution it ran as.
	const toolCallMessages = useMemo(() => {
		const map = new Map<string, MessagePublic>();
		for (const msg of messages) {
			if (msg.role === "tool_call" && msg.tool_call_id) {
				map.set(msg.tool_call_id, msg);
			}
		}
		return map;
	}, [messages]);

	// Create a unified timeline of messages and system events
	const timeline = useMemo<TimelineItem[]>(() => {
		const items: TimelineItem[] = [];
		let currentToolGroup: MessagePublic[] = [];
		const placedEventIds = new Set<string>();
		const eventsByTurnId = new Map<string, SystemEvent[]>();
		for (const event of systemEvents) {
			if (!event.turnId) continue;
			const turnEvents = eventsByTurnId.get(event.turnId) ?? [];
			turnEvents.push(event);
			eventsByTurnId.set(event.turnId, turnEvents);
		}

		const flushToolGroup = () => {
			if (currentToolGroup.length > 0) {
				items.push({
					type: "tool_group",
					data: [...currentToolGroup],
					timestamp: currentToolGroup[0].created_at,
				});
				currentToolGroup = [];
			}
		};

		for (const msg of messages) {
			// Skip role: "tool" messages - they're for API compatibility only
			if (msg.role === "tool") {
				continue;
			}

			if (msg.subagent) {
				flushToolGroup();
				items.push({ type: "subagent", data: msg.subagent, message: msg, timestamp: msg.created_at });
			} else if (msg.role === "tool_call") {
				currentToolGroup.push(msg);
			} else {
				flushToolGroup();
				items.push({
					type: "message",
					data: msg,
					timestamp: msg.created_at,
				});

				if (msg.role === "user") {
					const runtimeMessage = msg as ChatRuntimeMessage;
					const turnIds = [msg.id, runtimeMessage.local_id].filter(
						(value): value is string => Boolean(value),
					);
					for (const turnId of turnIds) {
						for (const event of eventsByTurnId.get(turnId) ?? []) {
							if (placedEventIds.has(event.id)) continue;
							items.push({
								type: "event",
								data: event,
								timestamp: event.timestamp,
							});
							placedEventIds.add(event.id);
						}
					}
				}
			}
		}
		flushToolGroup();

		// Events created before turn anchoring was available retain their timestamp
		// position. Anchored events are already placed immediately after the user
		// message that caused them, independent of browser/server clock skew.
		for (const event of systemEvents) {
			if (placedEventIds.has(event.id)) continue;
			const eventItem: TimelineItem = {
				type: "event",
				data: event,
				timestamp: event.timestamp,
			};
			const insertionIndex = items.findIndex(
				(item) =>
					new Date(item.timestamp).getTime() >
					new Date(event.timestamp).getTime(),
			);
			if (insertionIndex === -1) items.push(eventItem);
			else items.splice(insertionIndex, 0, eventItem);
		}

		return items;
	}, [messages, systemEvents]);

	const { preludeItems, turns } = useMemo(() => {
		const prelude: TimelineItem[] = [];
		const groupedTurns: ConversationTurn[] = [];
		let currentTurn: ConversationTurn | null = null;

		// Reader grants expose individual messages, never the intermediate
		// steps of a run. Keep adjacent replies in the ordinary message list.
		if (readOnly) {
			const correspondence = timeline.filter((item) =>
				item.type === "message" &&
				(item.data.role === "user" || item.data.role === "assistant") &&
				!item.data.tool_calls?.length,
			);
			return { preludeItems: correspondence, turns: [] };
		}

		for (const item of timeline) {
			if (item.type === "message" && item.data.role === "user") {
				currentTurn = { user: item, activity: [] };
				groupedTurns.push(currentTurn);
			} else if (currentTurn) {
				currentTurn.activity.push(item);
			} else {
				prelude.push(item);
			}
		}

		return { preludeItems: prelude, turns: groupedTurns };
	}, [timeline, readOnly]);

	// Auto-scroll to bottom on new messages or events (only if user is at bottom)
	useEffect(() => {
		if (hash.startsWith("#chat-message-")) {
			const anchor = document.getElementById(hash.slice(1));
			if (anchor && focusedAnchor.current !== anchor) {
				anchor.focus({ preventScroll: true });
				anchor.scrollIntoView({ block: "center" });
				focusedAnchor.current = anchor;
				return;
			}
		} else {
			focusedAnchor.current = null;
		}
		if (isAtBottom) {
			messagesEndRef.current?.scrollIntoView({
				// Repeated smooth-scroll animations fight the activity collapse and
				// make streamed text feel unstable. Keep the live edge anchored, then
				// use the softer motion only for settled message changes.
				behavior: isStreaming ? "auto" : "smooth",
			});
		}
	}, [hash, messages, systemEvents, readOnly, isAtBottom, isStreaming]);

	// Handle send message
	const handleSendMessage = async (
		message: string,
		files: File[],
		modelProfileId: ChatModelProfileId | null,
	) => {
		let uploaded: AttachmentPublic[] = [];
		let targetConversationId = conversationId;
		let createdConversation: {
			id: string;
			agent_id?: string | null;
		} | null = null;
		try {
			if (!targetConversationId && files.length === 0 && !newConversationSpaceId) {
				targetConversationId = generateMessageId();
				// Stage the optimistic turn before activating the route. Activating an
				// empty conversation first gives React one render in which the message
				// query is loading and briefly flashes the history skeleton.
				const submission = sendMessage(
					message,
					targetConversationId,
					[],
					modelProfileId,
				);
				setActiveConversation(targetConversationId);
				setActiveAgent(null);
				navigate(`/chat/${targetConversationId}`, {
					state: { preserveChatDraft: true },
				});
				await submission;
				return;
			} else if (!targetConversationId) {
				createdConversation = await createConversation.mutateAsync({
					body: {
						channel: "chat",
						...(newConversationSpaceId && { space_id: newConversationSpaceId }),
					},
				});
				targetConversationId = createdConversation.id;
			}

			if (files.length > 0) {
				uploaded = (
					await uploadChatAttachments(targetConversationId, files)
				).attachments;
			}
			const submission = sendMessage(
				message,
				targetConversationId,
				uploaded,
				modelProfileId,
			);
			if (createdConversation) {
				setActiveConversation(createdConversation.id);
				setActiveAgent(createdConversation.agent_id ?? null);
				navigate(`/chat/${createdConversation.id}`, {
					state: { preserveChatDraft: true },
				});
			}
			await submission;
		} catch (error) {
			if (targetConversationId && uploaded.length > 0) {
				const cleanupConversationId = targetConversationId;
				await Promise.allSettled(
					uploaded.map((attachment) =>
						deleteUnboundChatAttachment(
							cleanupConversationId,
							attachment.id,
						),
					),
				);
			}

			throw error;
		}
	};

	const historyUnavailable = Boolean(
		(messagesError || restoreError) && !messages.length && !isStreaming && !systemEvents.length,
	);
	const loadingHistory = (isLoadingMessages || isRestoring) && !messages.length && !isStreaming;
	const composer = !readOnly && (
		<ChatInput
			key="composer"
			onSend={handleSendMessage}
			disabled={conversationId ? historyUnavailable || loadingHistory : createConversation.isPending}
			isLoading={isStreaming}
			onStop={stopStreaming}
			placeholder={agentName ? `Message ${agentName}...` : "Send a message..."}
			modelProfiles={modelProfiles}
			modelProfileId={effectiveModelProfileId}
			onModelProfileChange={setSelectedModelProfileId}
			contextUsage={contextUsage}
			textOnly={textOnly}
		/>
	);

	// Empty state
	if (!conversationId) {
		return (
			<div className="flex min-h-0 flex-1 flex-col items-center justify-center">
				<div className="flex min-h-0 w-full max-w-3xl flex-1 flex-col justify-center sm:flex-none">
					<div className="flex flex-1 items-center justify-center gap-2 px-4 sm:mb-3 sm:flex-none">
						<MessageSquare aria-hidden="true" className="size-5 text-primary" />
						<h2 className="text-lg font-semibold tracking-tight">
							{newConversationSpaceName ? `New Chat in ${newConversationSpaceName}` : "Start a conversation"}
						</h2>
					</div>
					<div className="order-3 sm:order-2 [&>[data-thread-composer]]:max-h-none">
						{composer}
					</div>
					{startContent && <div className="order-2 sm:order-3">{startContent}</div>}
				</div>
			</div>
		);
	}

	const historyError =
		messagesError || restoreError ? (
			<MessageHistoryError
				cached={localMessages.length > 0 || isStreaming}
				pending={fetchingMessages || isRestoring}
				onRetry={() => {
					void refetchMessages();
					retryRestore();
				}}
			/>
		) : null;

	if (historyUnavailable) {
		return (
			<div className="flex min-h-0 flex-1 flex-col">
				<div className="flex-1 overflow-y-auto">{historyError}</div>
				{composer}
			</div>
		);
	}

	// Loading state. If the durable runtime already has optimistic or streamed
	// state, render it immediately instead of flashing skeletons over the turn.
	if (loadingHistory) {
		return (
			<div className="flex-1 min-h-0 flex flex-col">
				<div
					role="status"
					aria-label="Loading messages"
					className="flex-1 p-4 space-y-4"
				>
					{[1, 2, 3].map((i) => (
						<div key={i} className="flex gap-3">
							<Skeleton className="h-8 w-8 rounded-full" />
							<div className="space-y-2 flex-1">
								<Skeleton className="h-4 w-20" />
								<Skeleton className="h-16 w-3/4" />
							</div>
						</div>
					))}
				</div>
				{composer}
			</div>
		);
	}

	// Empty conversation - check if no messages to display (excluding tool results)
	const hasDisplayableMessages = messages.some((msg) => !msg.tool_call_id);
	if (!hasDisplayableMessages && systemEvents.length === 0) {
		return (
			<div className="flex-1 min-h-0 flex flex-col">
				<div className="flex-1 min-h-0 flex flex-col items-center justify-center text-muted-foreground p-8">
					<Bot className="h-12 w-12 mb-4 opacity-20" />
					<h3 className="text-lg font-medium mb-2">
						{readOnly ? "No Messages Yet" : agentName ? `Chat with ${agentName}` : "Start a conversation"}
					</h3>
					{!readOnly && (
						<p className="text-sm text-center max-w-sm mb-6">
							Send a message to start the conversation. The AI
							assistant will respond to your questions and help with
							tasks.
						</p>
					)}
				</div>
				{composer}
			</div>
		);
	}

	// A sign-in is an action for the user, even when tool activity is collapsed.
	// Streaming and persisted messages can refer to the same failed call.
	const turnCards = (items: TimelineItem[]) => {
		const requests = new Map<string, NeedsReauthMetadata>();
		const routines = new Set<string>();
		function collect(name: string | null | undefined, result: unknown) {
			if (name === "schedule_routine" && result && typeof result === "object"
				&& "routine_id" in result && typeof result.routine_id === "string") {
				routines.add(result.routine_id);
				return;
			}
			const metadata = extractNeedsReauth(result);
			if (metadata?.connection_id) {
				requests.set(`${metadata.kind ?? "mcp_server"}:${metadata.connection_id}`, metadata);
			}
		}
		for (const item of items) {
			if (item.type === "tool_group") {
				for (const tool of item.data) collect(tool.tool_name, tool.tool_result);
			} else if (item.type === "message") {
				for (const tool of item.data.tool_calls ?? []) {
					collect(
						tool.name,
						getToolExecution(conversationId, tool.id)?.result ??
						toolCallMessages.get(tool.id)?.tool_result ??
						toolResultMessages.get(tool.id)?.tool_result,
					);
				}
			}
		}
		return (
			<>
				{Array.from(routines, (id) => <RoutineConfirmation key={id} routineId={id} />)}
				{Array.from(requests, ([key, metadata]) => (
					<NeedsReauthCard key={key} metadata={metadata} />
				))}
			</>
		);
	};

	const renderTimelineItem = (
		item: TimelineItem,
		options: { includeArtifacts?: boolean } = {},
	) => {
		const includeArtifacts = options.includeArtifacts ?? true;
		if (item.type === "event") {
			return <ChatSystemEvent key={item.data.id} event={item.data} />;
		}

		if (item.type === "subagent") {
			return (
				<ChatSpecialistActivity
					key={item.data.run_id}
					activity={item.data}
					task={item.message.tool_input?.task}
					result={item.message.tool_result}
					canOpenRun={canOpenAgentRuns}
				/>
			);
		}

		if (item.type === "tool_group") {
			return (
				<div key={`tools-${item.data[0].id}`}>
					<ToolExecutionGroup className="ml-0 pl-0 [&>div:first-child]:hidden">
						{item.data.map((tc) => (
							<ToolExecutionBadge
								key={tc.id}
								toolCall={{
									id: tc.tool_call_id || tc.id,
									name: tc.tool_name || "unknown",
									arguments: tc.tool_input || {},
								}}
								status={
									tc.tool_state === "completed"
										? "success"
										: tc.tool_state === "error"
											? "failed"
											: tc.tool_state === "running"
												? "running"
												: "pending"
								}
								result={tc.tool_result}
								error={
									tc.tool_state === "error"
										? (tc.tool_result as { error?: string })
												?.error
										: undefined
								}
								durationMs={tc.duration_ms || undefined}
								className="!border-0 !bg-transparent !px-0 !text-muted-foreground shadow-none hover:!bg-transparent hover:!text-foreground"
							/>
						))}
					</ToolExecutionGroup>
					{includeArtifacts &&
						item.data.map((toolMessage) =>
							(toolMessage.attachments ?? []).length > 0 ? (
								<ChatAttachmentList
									key={`artifacts-${toolMessage.id}`}
									conversationId={conversationId}
									attachments={toolMessage.attachments ?? []}
									variant="artifact"
								/>
							) : null,
						)}
				</div>
			);
		}

		const msg = item.data;
		return (
			<MessageWithToolCards
				key={msg.id}
				message={msg}
				toolResultMessages={toolResultMessages}
				toolCallMessages={toolCallMessages}
				conversationId={conversationId}
				isStreaming={
					(msg as ChatRuntimeMessage).is_streaming ||
					msg.id === streamingMessageId
				}
			/>
		);
	};

	return (
		<div className="flex-1 min-h-0 flex flex-col h-full overflow-hidden">
			{historyError}
			{/* Messages Area */}
			<div
				ref={containerRef}
				onScroll={handleScroll}
				className="flex-1 overflow-y-auto scrollbar-thin scrollbar-thumb-muted scrollbar-track-transparent"
			>
				<div className="max-w-4xl mx-auto pt-2 sm:pt-4">
					{/* Unified user turns and their progressive activity */}
					{preludeItems.map((item) => renderTimelineItem(item))}
					{!readOnly && turnCards(preludeItems)}
					{turns.map((turn, turnIndex) => {
						const assistantIndexes = turn.activity
							.map((item, index) =>
								item.type === "message" &&
								item.data.role === "assistant" &&
								item.data.content?.trim()
									? index
									: -1,
							)
							.filter((index) => index >= 0);
						const finalAssistantIndex =
							assistantIndexes.at(-1) ?? -1;
						const finalAssistant =
							finalAssistantIndex >= 0
								? turn.activity[finalAssistantIndex]
								: undefined;
						const isActiveTurn =
							isStreaming && turnIndex === turns.length - 1;
						const isFinalResponseStreaming =
							isActiveTurn &&
							finalAssistant?.type === "message" &&
							(Boolean(
								(finalAssistant.data as ChatRuntimeMessage)
									.is_streaming,
							) ||
								finalAssistant.data.id === streamingMessageId);
						const runSummaryAssistant = turn.activity
							.filter(
								(
									item,
								): item is Extract<
									TimelineItem,
									{ type: "message" }
								> =>
									item.type === "message" &&
									item.data.role === "assistant" &&
									item.data.duration_ms != null,
							)
							.at(-1);
						const hasCompletedRun =
							Boolean(runSummaryAssistant) ||
							(finalAssistant?.type === "message" &&
								Boolean(
									(finalAssistant.data as ChatRuntimeMessage)
										.is_final,
								));
						const durationMs = runSummaryAssistant?.data.duration_ms;
						const tools = turn.activity.flatMap((item) =>
							item.type === "tool_group" ? item.data : [],
						);
						const runningTool = tools.reverse().find((tool) => tool.tool_state === "running");
						const detailItems = turn.activity.filter(
							(item, index) =>
								index !== finalAssistantIndex &&
								item.type !== "subagent" &&
								!(
									item.type === "event" &&
									item.data.type === "error"
								) &&
								!(
									item.type === "message" &&
									item.data.role === "assistant" &&
									!item.data.content?.trim() &&
									!(item.data.attachments ?? []).length &&
									!(item.data.tool_calls ?? []).length
								),
						);
						const specialists = turn.activity.filter((item) => item.type === "subagent");
						const callIds = new Set(tools.map((tool) => tool.tool_call_id || tool.id));
						for (const item of detailItems) {
							if (item.type !== "message") continue;
							for (const call of item.data.tool_calls ?? []) callIds.add(call.id);
						}
						const showRunSummary = hasCompletedRun &&
							(detailItems.length > 0 || (durationMs != null && specialists.length === 0));
						const errors = turn.activity.filter(
							(item) =>
								item.type === "event" &&
								item.data.type === "error",
						);
						const artifacts = turn.activity.flatMap((item) =>
							item.type === "tool_group"
								? item.data.flatMap(
										(tool) => tool.attachments ?? [],
									)
								: [],
						);

						return (
							<div key={`turn-${turn.user.timestamp}`}>
								{renderTimelineItem(turn.user)}
								{(isActiveTurn || showRunSummary) && (
									<ChatRunActivity
										isActive={isActiveTurn}
										durationMs={durationMs}
										toolCount={callIds.size}
										activeLabel={
											isFinalResponseStreaming
												? "Responding…"
												: getActiveRunLabel(
														runningTool?.tool_name,
														runningTool?.tool_input,
													)
										}
									>
										{detailItems.length > 0
											? detailItems.map((item) =>
													renderTimelineItem(item, {
														includeArtifacts: false,
													}),
												)
											: undefined}
									</ChatRunActivity>
								)}
								{artifacts.length > 0 && (
									<ChatAttachmentList
										conversationId={conversationId}
										attachments={artifacts}
										variant="artifact"
									/>
								)}
								{specialists.map((item) => renderTimelineItem(item))}
								{errors.map((item) => renderTimelineItem(item))}
								{finalAssistant &&
									renderTimelineItem(finalAssistant)}
								{turnCards(turn.activity)}
							</div>
						);
					})}

					{/* Todo List - persistent checklist from SDK */}
					{!readOnly && todos.length > 0 && (
						<TodoList todos={todos} className="my-4" />
					)}

					<div ref={messagesEndRef} />
				</div>
			</div>

			{/* Input Area */}
			{composer}
		</div>
	);
}
