/**
 * Chat API hooks using openapi-react-query pattern
 *
 * Provides hooks for:
 * - Listing, creating, and deleting conversations
 * - Fetching messages
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { $api, apiClient } from "@/lib/api-client";
import { toast } from "sonner";
import type { components } from "@/lib/v1";
import { getChatModelProfiles } from "@/services/chatModels";
import { deriveActiveRun } from "@/lib/chat-runtime";
import { useChatStore } from "@/stores/chatStore";

export type ConversationSummary = components["schemas"]["ConversationSummary"];
export type MessagePublic = components["schemas"]["MessagePublic"];

/** Helper to extract error message from API error response */
function getErrorMessage(error: unknown, fallback: string): string {
	if (typeof error === "object" && error && "message" in error) {
		return String((error as Record<string, unknown>)["message"]);
	}
	if (error instanceof Error) {
		return error.message;
	}
	return fallback;
}

// ==================== API Functions ====================

/** Get messages for a conversation */
interface MessageWindowOptions {
	beforeSequence?: number;
	limit?: number;
}

export async function getMessages(
	conversationId: string,
	{ beforeSequence, limit }: MessageWindowOptions = {},
): Promise<MessagePublic[]> {
	const { data, error } = await apiClient.GET(
		"/api/chat/conversations/{conversation_id}/messages",
		{
			params: {
				path: { conversation_id: conversationId },
				query: {
					before_sequence: beforeSequence,
					limit,
				},
			},
		},
	);
	if (error)
		throw new Error(getErrorMessage(error, "Failed to fetch messages"));
	return data || [];
}

// ==================== Query Hooks ====================

/** Hook to fetch conversations, with optional saved-work records beyond recents. */
export function useConversations({
	includeIds,
	spaceId,
}: {
	includeIds?: string[];
	spaceId?: string | null;
} = {}) {
	return $api.useQuery("get", "/api/chat/conversations", {
		params: {
			query: {
				include_ids: includeIds?.length ? includeIds : undefined,
				space_id: spaceId ?? undefined,
			},
		},
	});
}

// A draft gets a client ID before POST /chat/runs creates the conversation.
// Neither detail nor message history exists until the first turn is accepted.
function useHistoryEnabled(conversationId: string | undefined) {
	return useChatStore((state) => {
		if (!conversationId) return false;
		const projection = state.projectionsByConversation[conversationId];
		return !projection?.messages[0]?.is_optimistic ||
			deriveActiveRun(projection)?.status !== "pending";
	});
}

/** Hook to fetch a specific conversation */
export function useConversation(conversationId: string | undefined) {
	return $api.useQuery(
		"get",
		"/api/chat/conversations/{conversation_id}",
		{ params: { path: { conversation_id: conversationId ?? "" } } },
		{ enabled: useHistoryEnabled(conversationId) },
	);
}

/** Hook to fetch messages for a conversation */
export function useMessages(conversationId: string | undefined) {
	return $api.useQuery(
		"get",
		"/api/chat/conversations/{conversation_id}/messages",
		{ params: { path: { conversation_id: conversationId ?? "" } } },
		{ enabled: useHistoryEnabled(conversationId) },
	);
}

/** Hook to fetch the administrator-governed Chat model profiles. */
export function useChatModelProfiles() {
	return useQuery({
		queryKey: ["chat-model-profiles"],
		queryFn: getChatModelProfiles,
		staleTime: 5 * 60 * 1000,
	});
}

// ==================== Mutation Hooks ====================

/** Hook to create a new conversation */
export function useCreateConversation() {
	const queryClient = useQueryClient();
	const { addConversation, setActiveConversation } = useChatStore();

	return $api.useMutation("post", "/api/chat/conversations", {
		onSuccess: (data) => {
			// Add to local state
			const summary: ConversationSummary = {
				id: data.id,
				agent_id: data.agent_id,
				agent_name: data.agent_name ?? null,
				title: data.title ?? null,
				updated_at: data.updated_at ?? new Date().toISOString(),
				last_message_preview: null,
				read_only: false,
			};
			addConversation(summary);
			setActiveConversation(data.id);

			// Invalidate conversations query
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/chat/conversations"],
			});
		},
		onError: (error) => {
			toast.error("Failed to start conversation", {
				description: getErrorMessage(error, "Unknown error"),
			});
		},
	});
}

/** Hook to delete a conversation */
export function useDeleteConversation() {
	const queryClient = useQueryClient();
	const removeConversation = useChatStore(
		(state) => state.removeConversation,
	);

	return $api.useMutation(
		"delete",
		"/api/chat/conversations/{conversation_id}",
		{
			onSuccess: (_, variables) => {
				const conversationId = (
					variables.params as { path: { conversation_id: string } }
				).path.conversation_id;

				// Remove from local state
				removeConversation(conversationId);

				// Invalidate queries
				queryClient.invalidateQueries({
					queryKey: ["get", "/api/chat/conversations"],
				});

				toast.success("Conversation deleted");
			},
		},
	);
}
