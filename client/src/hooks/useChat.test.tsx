import { expect, it, vi } from "vitest";

const { useQuery } = vi.hoisted(() => ({ useQuery: vi.fn() }));

vi.mock("@/lib/api-client", () => ({
	$api: { useQuery },
	apiClient: {},
}));

vi.mock("@tanstack/react-query", () => ({
	useQuery: vi.fn(),
	useQueryClient: vi.fn(),
}));

vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

const projections = vi.hoisted(() => ({} as Record<string, ChatProjection>));
vi.mock("@/stores/chatStore", () => ({
	useChatStore: (select: (state: { projectionsByConversation: typeof projections }) => boolean) =>
		select({ projectionsByConversation: projections }),
}));

import { makeEmptyChatProjection, stageOptimisticUserTurn, type ChatProjection } from "@/lib/chat-runtime";
import { useConversation, useConversations, useMessages } from "./useChat";

it("scopes recents to the selected space while including saved work IDs", () => {
	useConversations({
		spaceId: "space-1",
		includeIds: ["older-pinned-chat"],
	});

	expect(useQuery).toHaveBeenCalledWith("get", "/api/chat/conversations", {
		params: {
			query: {
				space_id: "space-1",
				include_ids: ["older-pinned-chat"],
			},
		},
	});
});

it.each([useConversation, useMessages])(
	"defers %s until the server accepts the first optimistic turn",
	(useHistory) => {
		const draft = stageOptimisticUserTurn(makeEmptyChatProjection("draft"), {
			run_id: "run",
			user_message_id: "question",
			content: "Check a ticket",
		});
		projections.draft = draft;
		useHistory("draft");
		expect(useQuery.mock.lastCall?.[3]).toEqual({ enabled: false });
		useHistory("existing");
		expect(useQuery.mock.lastCall?.[3]).toEqual({ enabled: true });

		draft.runs.run.status = "running";
		useHistory("draft");
		expect(useQuery.mock.lastCall?.[3]).toEqual({ enabled: true });
		delete projections.draft;
	},
);
