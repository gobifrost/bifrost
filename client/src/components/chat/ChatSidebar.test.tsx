/**
 * Component tests for ChatSidebar.
 *
 * Covers:
 *   - Loading state renders skeletons
 *   - Empty state renders the "No conversations yet" copy
 *   - Conversation list render + search filters by title/agent/preview
 *   - New Chat clears selection and navigates to a blank draft route
 *   - Active conversation gets the bg-accent highlight class
 *   - Delete flow opens confirm dialog and triggers mutation on confirm
 *
 * useChat hooks, the chatStore, and useNavigate are mocked so nothing hits
 * real network or the browser history.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";

// --- mocks --------------------------------------------------------------

const conversationsRef: {
	data: Array<Record<string, unknown>> | undefined;
	isLoading: boolean;
} = { data: [], isLoading: false };

const mockCreateMutate = vi.fn();
const mockDeleteMutate = vi.fn();
const mockUpdatePreference = vi.fn();
const mockMoveNextUp = vi.fn();
const workPreferencesRef: {
	isLoading: boolean;
	preferences: Record<
		string,
		{ next_up: boolean; defer_until?: string | null; label?: string | null }
	>;
	order: string[];
} = { preferences: {}, order: [], isLoading: false };
const spacesRef: { spaces: Array<{ id: string; name: string }> } = {
	spaces: [],
};

vi.mock("@/hooks/useChat", () => ({
	useConversations: () => ({
		data: conversationsRef.data,
		isLoading: conversationsRef.isLoading,
	}),
	useCreateConversation: () => ({
		mutate: mockCreateMutate,
		isPending: false,
	}),
	useDeleteConversation: () => ({
		mutate: mockDeleteMutate,
		isPending: false,
	}),
}));

// Chat store: we only need a handful of selectors / setters.
const storeState = {
	activeConversationId: null as string | null,
	setActiveConversation: vi.fn(),
	setActiveAgent: vi.fn(),
};

vi.mock("@/stores/chatStore", () => ({
	useChatStore: <T,>(selector?: (s: typeof storeState) => T) =>
		selector ? selector(storeState) : storeState,
}));

vi.mock("./useChatSpaces", () => ({
	useChatSpaceSelection: () => ({
		selectedSpaceId: null,
		selectedSpace: null,
		selectSpace: vi.fn(),
	}),
	useChatWorkPreferences: () => ({
		isLoading: workPreferencesRef.isLoading,
		preferences: workPreferencesRef.preferences,
		order: workPreferencesRef.order,
		isSaving: false,
		updatePreference: mockUpdatePreference,
		moveNextUp: mockMoveNextUp,
	}),
	useChatSpaces: () => spacesRef,
	useSnoozedChats: (preferences: typeof workPreferencesRef.preferences) =>
		new Set(
			Object.entries(preferences)
				.filter(([, mark]) =>
					mark.defer_until
						? Date.parse(mark.defer_until) > Date.now()
						: false,
				)
				.map(([id]) => id),
		),
}));

const mockNavigate = vi.fn();
vi.mock("react-router-dom", async () => {
	const actual =
		await vi.importActual<typeof import("react-router-dom")>(
			"react-router-dom",
		);
	return { ...actual, useNavigate: () => mockNavigate };
});

import { ChatSidebar } from "./ChatSidebar";

function conv(overrides: Record<string, unknown>) {
	return {
		id: "conv-1",
		agent_id: "agent-1",
		agent_name: "SupportBot",
		title: "Test conversation",
		updated_at: new Date().toISOString(),
		last_message_preview: "Hello there",
		...overrides,
	};
}

beforeEach(() => {
	localStorage.clear();
	conversationsRef.data = [];
	conversationsRef.isLoading = false;
	storeState.activeConversationId = null;
	storeState.setActiveConversation.mockReset();
	storeState.setActiveAgent.mockReset();
	mockCreateMutate.mockReset();
	mockDeleteMutate.mockReset();
	mockUpdatePreference.mockReset();
	mockMoveNextUp.mockReset();
	workPreferencesRef.isLoading = false;
	workPreferencesRef.preferences = {};
	workPreferencesRef.order = [];
	spacesRef.spaces = [];
	mockNavigate.mockReset();
});

// --- tests --------------------------------------------------------------

describe("ChatSidebar — loading & empty states", () => {
	it("renders skeleton rows while conversations are loading", () => {
		conversationsRef.data = undefined;
		conversationsRef.isLoading = true;
		const { container } = renderWithProviders(<ChatSidebar />);
		// Skeleton rows use the "Skeleton" component; happy-dom renders them
		// as animated divs. We assert at least one placeholder row is present.
		expect(
			container.querySelectorAll(".animate-pulse").length,
		).toBeGreaterThan(0);
	});

	it("shows the 'No conversations yet' empty state", () => {
		renderWithProviders(<ChatSidebar />);
		expect(screen.getByText(/no conversations yet/i)).toBeInTheDocument();
	});
});

describe("ChatSidebar — conversation list", () => {
	it("waits for personal organization before showing recent chats", () => {
		workPreferencesRef.isLoading = true;
		conversationsRef.data = [conv({ id: "c-1", title: "Filed conversation" })];
		renderWithProviders(<ChatSidebar />);
		expect(screen.getByRole("status", { name: "Loading conversations" })).toBeVisible();
		expect(screen.queryByText("Filed conversation")).toBeNull();
	});

	it("distinguishes the active conversation with a primary fill and leading accent", () => {
		conversationsRef.data = [
			conv({ id: "c-1", title: "First" }),
			conv({ id: "c-2", title: "Second" }),
		];
		storeState.activeConversationId = "c-2";

		renderWithProviders(<ChatSidebar />);
		expect(screen.getByText("First")).toBeInTheDocument();
		const secondRow = screen.getByText("Second").closest("div.group");
		expect(secondRow).toHaveClass("bg-primary/10", "before:bg-primary");
		expect(
			screen.getByRole("button", { name: /open second/i }),
		).toBeInTheDocument();
	});

	it("uses the same understated treatment for chat list section headings", () => {
		conversationsRef.data = [conv({ id: "pinned", title: "Pinned" })];
		workPreferencesRef.preferences = { pinned: { next_up: true } };
		workPreferencesRef.order = ["pinned"];

		renderWithProviders(<ChatSidebar />);

		for (const heading of [
			screen.getByRole("button", { name: /^next up$/i }),
			screen.getByRole("button", { name: /^recents$/i }),
		]) {
			expect(heading).toHaveClass(
				"text-xs",
				"font-semibold",
				"text-muted-foreground",
			);
		}
	});

	it("finds shared conversations by source and identifies them in results", async () => {
		conversationsRef.data = [
			conv({ id: "a", title: "Look at this", agent_name: null, read_only: true, source_label: "Discord DM" }),
			conv({ id: "b", title: "Other chat" }),
		];
		const { user } = renderWithProviders(<ChatSidebar />);
		await user.click(screen.getByRole("button", { name: "Search Chats" }));
		await user.type(screen.getByPlaceholderText("Search chats…"), "discord");
		expect(screen.getByRole("option", { name: /look at this.*discord dm.*read only/i })).toBeVisible();
		expect(screen.queryByRole("option", { name: /other chat/i })).toBeNull();
	});

	it("opens Search Chats and filters conversations without changing the recents list", async () => {
		conversationsRef.data = [
			conv({ id: "c-1", title: "Alpha" }),
			conv({ id: "c-2", title: "Beta" }),
		];
		const { user } = renderWithProviders(<ChatSidebar />);

		await user.click(screen.getByRole("button", { name: "Search Chats" }));
		await user.type(screen.getByPlaceholderText("Search chats…"), "alp");

		expect(
			screen.getByRole("option", { name: /alpha/i }),
		).toBeInTheDocument();
		expect(
			screen.queryByRole("option", { name: /beta/i }),
		).not.toBeInTheDocument();
		await user.keyboard("{Escape}");
		expect(
			screen.getByRole("button", { name: /open beta/i }),
		).toBeInTheDocument();
	});

	it("finds a chat by personal label and lets the user reuse or remove that label", async () => {
		conversationsRef.data = [
			conv({ id: "a", title: "Alpha" }),
			conv({ id: "b", title: "Beta" }),
		];
		workPreferencesRef.preferences = { a: { next_up: false, label: "Review" } };
		const { user } = renderWithProviders(<ChatSidebar />);
		await user.click(screen.getByRole("button", { name: "Search Chats" }));
		await user.type(screen.getByPlaceholderText("Search chats…"), "review");
		expect(screen.getByRole("option", { name: /alpha.*review/i })).toBeVisible();
		expect(screen.queryByRole("option", { name: /beta/i })).toBeNull();
		await user.keyboard("{Escape}");

		await user.click(screen.getByRole("button", { name: /chat actions for beta/i }));
		await user.click(screen.getByRole("menuitem", { name: "Set Label" }));
		await user.type(screen.getByRole("combobox", { name: "Find or Create a Label" }), "REVIEW");
		expect(screen.queryByRole("option", { name: /create/i })).toBeNull();
		await user.click(screen.getByRole("option", { name: "Review" }));
		expect(mockUpdatePreference).toHaveBeenCalledWith("b", { label: "Review" });

		await user.click(screen.getByRole("button", { name: /chat actions for alpha/i }));
		await user.click(screen.getByRole("menuitem", { name: "Set Label" }));
		await user.click(screen.getByRole("option", { name: "Remove Label" }));
		expect(mockUpdatePreference).toHaveBeenCalledWith("a", { label: null });
	});

	it("collapses and restores recents", async () => {
		conversationsRef.data = [conv({ id: "c-1", title: "Alpha" })];
		const { user } = renderWithProviders(<ChatSidebar />);
		const recents = screen.getByRole("button", { name: /recents/i });

		expect(recents).toHaveAttribute("aria-expanded", "true");
		await user.click(recents);

		expect(recents).toHaveAttribute("aria-expanded", "false");
		expect(
			screen.queryByRole("button", { name: /open alpha/i }),
		).not.toBeInTheDocument();
	});

	it("organizes saved pins and snoozes separately from recents", async () => {
		const future = new Date(Date.now() + 60 * 60 * 1000).toISOString();
		conversationsRef.data = [
			conv({ id: "pinned", title: "Pinned" }),
			conv({ id: "snoozed", title: "Snoozed" }),
			conv({ id: "recent", title: "Recent" }),
		];
		workPreferencesRef.preferences = {
			pinned: { next_up: true },
			snoozed: { next_up: false, defer_until: future },
		};
		workPreferencesRef.order = ["pinned"];

		renderWithProviders(<ChatSidebar />);

		expect(
			screen.getByRole("button", { name: /^next up$/i }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("button", { name: /^snoozed$/i }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("button", { name: /recents/i }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("button", { name: /open pinned/i }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("button", { name: /open snoozed/i }),
		).toHaveAccessibleDescription(/Returns /);
		expect(
			screen.getByRole("button", { name: /open recent/i }),
		).toBeInTheDocument();
	});

	it("moves adjacent Next Up chats using their global saved-order positions", async () => {
		conversationsRef.data = [
			conv({ id: "first", title: "First" }),
			conv({ id: "second", title: "Second" }),
		];
		workPreferencesRef.preferences = {
			first: { next_up: true },
			second: { next_up: true },
		};
		workPreferencesRef.order = ["first", "second"];
		const { user } = renderWithProviders(<ChatSidebar />);

		await user.click(
			screen.getByRole("button", { name: /chat actions for first/i }),
		);
		await user.click(screen.getByRole("menuitem", { name: "Move Later" }));

		expect(mockMoveNextUp).toHaveBeenCalledWith("first", 1);
	});

	it("keeps each chat's authorized space context in the All Chats view", () => {
		conversationsRef.data = [
			conv({ id: "alpha", title: "Alpha", space_id: "space-a" }),
			conv({ id: "beta", title: "Beta", space_id: "space-b" }),
		];
		spacesRef.spaces = [
			{ id: "space-a", name: "Acme" },
			{ id: "space-b", name: "Beacon" },
		];

		renderWithProviders(<ChatSidebar />);

		expect(screen.getByText("Acme")).toBeInTheDocument();
		expect(screen.getByText("Beacon")).toBeInTheDocument();
	});

	it("navigates when an existing conversation is clicked", async () => {
		conversationsRef.data = [conv({ id: "c-1", title: "Alpha" })];
		const { user } = renderWithProviders(<ChatSidebar />);

		await user.click(screen.getByText("Alpha"));

		expect(storeState.setActiveConversation).toHaveBeenCalledWith("c-1");
		expect(mockNavigate).toHaveBeenCalledWith("/chat/c-1");
	});

	it("notifies the parent after selecting a conversation", async () => {
		conversationsRef.data = [conv({ id: "c-1", title: "Alpha" })];
		const onConversationSelected = vi.fn();
		const { user } = renderWithProviders(
			<ChatSidebar onConversationSelected={onConversationSelected} />,
		);

		await user.click(screen.getByText("Alpha"));

		expect(onConversationSelected).toHaveBeenCalledOnce();
	});
});

describe("ChatSidebar — new chat", () => {
	it("clears selection and navigates to a blank draft route", async () => {
		storeState.activeConversationId = "c-1";
		const { user } = renderWithProviders(<ChatSidebar />);

		await user.click(screen.getByRole("button", { name: /new chat/i }));

		expect(mockCreateMutate).not.toHaveBeenCalled();
		expect(storeState.setActiveConversation).toHaveBeenCalledWith(null);
		expect(storeState.setActiveAgent).toHaveBeenCalledWith(null);
		expect(mockNavigate).toHaveBeenCalledWith("/chat");
	});

	it("notifies the parent after opening a blank draft route", async () => {
		const onConversationSelected = vi.fn();
		const { user } = renderWithProviders(
			<ChatSidebar onConversationSelected={onConversationSelected} />,
		);

		await user.click(screen.getByRole("button", { name: /new chat/i }));

		expect(onConversationSelected).toHaveBeenCalledOnce();
	});
});

describe("ChatSidebar — delete flow", () => {
	it("keeps the label editor open and explains when saving fails", async () => {
		conversationsRef.data = [conv({ id: "c-1", title: "Alpha" })];
		mockUpdatePreference.mockRejectedValueOnce(new Error("stale revision"));
		const { user } = renderWithProviders(<ChatSidebar />);

		await user.click(
			screen.getByRole("button", { name: /chat actions for alpha/i }),
		);
		await user.click(screen.getByRole("menuitem", { name: "Set Label" }));
		await user.type(screen.getByRole("combobox", { name: "Find or Create a Label" }), "Urgent");
		await user.click(screen.getByRole("option", { name: "Create “Urgent”" }));

		expect(screen.getByText("Set Chat Label")).toBeInTheDocument();
		expect(
			screen.getByText(/could not save chat organization/i),
		).toBeInTheDocument();
	});

	it("keeps the chat actions menu available on touch layouts", () => {
		conversationsRef.data = [conv({ id: "c-1", title: "Alpha" })];
		renderWithProviders(<ChatSidebar />);

		const actionsButton = screen.getByRole("button", {
			name: /chat actions for alpha/i,
		});

		expect(actionsButton).toBeVisible();
		expect(actionsButton.className).toContain("size-11");
	});

	it("opens the confirm dialog and triggers delete on confirm", async () => {
		conversationsRef.data = [conv({ id: "c-1", title: "Alpha" })];
		const { user, container } = renderWithProviders(<ChatSidebar />);

		const actionsButton = screen.getByRole("button", {
			name: /chat actions for alpha/i,
		});
		await user.click(actionsButton);
		await user.click(screen.getByRole("menuitem", { name: "Delete Chat" }));

		// Confirm dialog surfaces the conversation title.
		expect(
			await screen.findByText(/delete conversation/i),
		).toBeInTheDocument();

		await user.click(screen.getByRole("button", { name: /^delete$/i }));

		expect(mockDeleteMutate).toHaveBeenCalledWith(
			{
				params: { path: { conversation_id: "c-1" } },
			},
			expect.objectContaining({
				onSuccess: expect.any(Function),
				onError: expect.any(Function),
			}),
		);

		// Avoid an unused-variable warning from the test harness.
		void container;
	});
});
