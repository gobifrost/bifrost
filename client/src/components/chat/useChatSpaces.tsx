import {
	createContext,
	useContext,
	useEffect,
	useMemo,
	useState,
	type ReactNode,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import { $api } from "@/lib/api-client";
import type { components } from "@/lib/v1";

export type ChatSpace = components["schemas"]["ChatSpacePublic"];
export type ChatSpaceCreate = components["schemas"]["ChatSpaceCreate"];
export type ChatSpaceUpdate = components["schemas"]["ChatSpaceUpdate"];
type ChatWorkMark = components["schemas"]["ChatWorkMark"];
type ChatWorkPreferenceState = components["schemas"]["ChatWorkPreferenceState"];
export type ChatWorkPreferencePatch = Partial<ChatWorkMark>;

export interface ChatSpaceIdentity {
	id: string;
	name: string;
}

interface ChatSpaceSelectionValue {
	selectedSpaceId: string | null;
	selectedSpace: ChatSpaceIdentity | null;
	selectSpace: (spaceId: string | null) => void;
}

const ChatSpaceSelectionContext = createContext<ChatSpaceSelectionValue | null>(
	null,
);

export function ChatSpaceSelectionProvider({
	children,
	spaces = [],
}: {
	children: ReactNode;
	spaces?: readonly ChatSpaceIdentity[];
}) {
	const [selectedSpaceId, selectSpace] = useState<string | null>(null);
	const value = useMemo<ChatSpaceSelectionValue>(
		() => ({
			selectedSpaceId,
			selectedSpace:
				spaces.find((space) => space.id === selectedSpaceId) ?? null,
			selectSpace,
		}),
		[selectedSpaceId, spaces],
	);

	return (
		<ChatSpaceSelectionContext.Provider value={value}>
			{children}
		</ChatSpaceSelectionContext.Provider>
	);
}

export function useChatSpaceSelection() {
	const value = useContext(ChatSpaceSelectionContext);
	if (!value) {
		throw new Error(
			"useChatSpaceSelection must be used within ChatSpaceSelectionProvider",
		);
	}
	return value;
}

export function useChatSpaces() {
	const queryClient = useQueryClient();
	const spacesQuery = $api.useQuery("get", "/api/chat/spaces", {});
	const invalidate = () => {
		void queryClient.invalidateQueries({
			queryKey: ["get", "/api/chat/spaces"],
		});
		void queryClient.invalidateQueries({
			queryKey: ["get", "/api/chat/conversations"],
		});
	};
	const create = $api.useMutation("post", "/api/chat/spaces", {
		onSuccess: invalidate,
	});
	const rename = $api.useMutation("patch", "/api/chat/spaces/{space_id}", {
		onSuccess: invalidate,
	});
	const remove = $api.useMutation("delete", "/api/chat/spaces/{space_id}", {
		onSuccess: invalidate,
	});
	const move = $api.useMutation(
		"put",
		"/api/chat/conversations/{conversation_id}/space",
		{ onSuccess: invalidate },
	);

	return {
		spaces: spacesQuery.data ?? [],
		isLoading: spacesQuery.isLoading,
		createSpace: (data: ChatSpaceCreate) =>
			create.mutateAsync({ body: data }),
		renameSpace: (spaceId: string, data: ChatSpaceUpdate) =>
			rename.mutateAsync({
				params: { path: { space_id: spaceId } },
				body: data,
			}),
		deleteSpace: (spaceId: string) =>
			remove.mutateAsync({ params: { path: { space_id: spaceId } } }),
		moveConversation: ({
			conversationId,
			spaceId,
		}: {
			conversationId: string;
			spaceId: string | null;
		}) =>
			move.mutateAsync({
				params: { path: { conversation_id: conversationId } },
				body: { space_id: spaceId },
			}),
		isMoving: move.isPending,
		isSaving: create.isPending || rename.isPending,
		isDeleting: remove.isPending,
	};
}

export function ChatSpaceSelectionBoundary({
	children,
}: {
	children: ReactNode;
}) {
	const { spaces } = useChatSpaces();
	return (
		<ChatSpaceSelectionProvider spaces={spaces}>
			{children}
		</ChatSpaceSelectionProvider>
	);
}

export function useSnoozedChats(marks: Record<string, ChatWorkMark>) {
	const [now, setNow] = useState(Date.now);
	const snoozed = new Set<string>();
	let nextWake = Infinity;
	for (const [id, mark] of Object.entries(marks)) {
		if (!mark.defer_until) continue;
		const until = Date.parse(mark.defer_until);
		if (until > now) {
			snoozed.add(id);
			nextWake = Math.min(nextWake, until);
		}
	}
	useEffect(() => {
		if (!Number.isFinite(nextWake)) return;
		const delay = Math.min(
			Math.max(0, nextWake - Date.now()),
			2_147_483_647,
		);
		const timer = window.setTimeout(() => setNow(Date.now()), delay);
		return () => window.clearTimeout(timer);
	}, [nextWake, now]);
	return snoozed;
}

export function useChatWorkPreferences() {
	const queryClient = useQueryClient();
	const preferenceQuery = $api.useQuery(
		"get",
		"/api/chat/work-preferences",
		{},
	);
	const save = $api.useMutation("put", "/api/chat/work-preferences", {
		onSuccess: () => {
			void queryClient.invalidateQueries({
				queryKey: ["get", "/api/chat/work-preferences"],
			});
		},
		onError: () => {
			// A conflicting revision must not remain cached; a conscious retry
			// should start from the current server revision and state.
			void queryClient.invalidateQueries({
				queryKey: ["get", "/api/chat/work-preferences"],
			});
		},
	});
	const preference = preferenceQuery.data;
	const marks = preference?.state.marks ?? {};
	const order = preference?.state.order ?? [];

	function saveState(state: ChatWorkPreferenceState) {
		if (!preference) {
			return Promise.reject(
				new Error("Chat organization is still loading."),
			);
		}
		return save.mutateAsync({
			body: {
				expected_revision: preference.revision,
				state,
			},
		});
	}

	function updatePreference(
		conversationId: string,
		patch: ChatWorkPreferencePatch,
	) {
		const nextMarks = { ...marks };
		const nextMark = {
			...(nextMarks[conversationId] ?? { next_up: false }),
			...Object.fromEntries(
				Object.entries(patch).filter(
					([, value]) => value !== undefined,
				),
			),
		} as ChatWorkMark;
		if (!nextMark.next_up && !nextMark.label && !nextMark.defer_until) {
			delete nextMarks[conversationId];
		} else {
			nextMarks[conversationId] = nextMark;
		}
		const nextOrder = order.filter((id) => nextMarks[id]?.next_up);
		if (nextMark.next_up && !nextOrder.includes(conversationId)) {
			nextOrder.push(conversationId);
		}
		return saveState({ marks: nextMarks, order: nextOrder });
	}

	function moveNextUp(conversationId: string, targetIndex: number) {
		const nextOrder = order.filter((id) => id !== conversationId);
		nextOrder.splice(
			Math.max(0, Math.min(targetIndex, nextOrder.length)),
			0,
			conversationId,
		);
		return saveState({ marks, order: nextOrder });
	}

	return {
		preferences: marks,
		order,
		isLoading: preferenceQuery.isLoading,
		isSaving: save.isPending,
		updatePreference,
		moveNextUp,
	};
}
