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

vi.mock("@/stores/chatStore", () => ({ useChatStore: vi.fn() }));

import { useConversations } from "./useChat";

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
