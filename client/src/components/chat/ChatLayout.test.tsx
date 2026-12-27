/**
 * Component tests for ChatLayout.
 *
 * ChatLayout wires the sidebar + window and owns the desktop sidebar toggle
 * + initial-conversation seeding. We stub the two children so we can focus
 * on the layout behavior itself.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";

// Stub the children — their own tests cover their behavior.
vi.mock("./ChatSidebar", () => ({
	ChatSidebar: ({
		onConversationSelected, onClose, spaces,
	}: {
		onClose?: () => void;
		spaces?: React.ReactNode | ((onNewChat: () => void) => React.ReactNode);
		onConversationSelected?: () => void;
	}) => (
		<div data-marker="sidebar">
			{typeof spaces === "function"
				? spaces(onConversationSelected ?? (() => undefined))
				: spaces}
			<button type="button" onClick={onClose} aria-label="Close chat sidebar" />
			<button type="button" onClick={onConversationSelected}>
				Mock select conversation
			</button>
		</div>
	),
}));
vi.mock("./ChatWindow", () => ({
	ChatWindow: ({
		conversationId,
		agentName,
		textOnly,
		readOnly,
		startContent,
	}: {
		conversationId?: string;
		agentName?: string | null;
		textOnly?: boolean;
		readOnly?: boolean;
		startContent?: React.ReactNode;
	}) => (
		<div data-marker="window" data-read-only={readOnly}>
			{conversationId ?? "no-convo"}|{agentName ?? "no-agent"}|
			{String(textOnly)}{startContent}
		</div>
	),
}));
vi.mock("./ArtifactsLibrary", () => ({
	ArtifactsLibrary: () => (
		<div data-marker="artifacts-library">Artifacts library</div>
	),
}));
vi.mock("./ChatConversationSpaceMenu", () => ({
	ChatConversationSpaceMenu: () => <div data-marker="space-menu" />,
}));
vi.mock("./ChatSpacesNav", () => ({
	ChatSpacesNav: () => <div data-marker="spaces-nav" />,
}));
vi.mock("./ChatStartWorkList", () => ({
	ChatStartWorkList: () => <div data-marker="start-work-list" />,
}));
vi.mock("./useChatSpaces", () => ({
	useChatSpaceSelection: () => ({ selectedSpaceId: null }),
}));

const workspaceNavigationRef: {
	value: { openMobileNavigation: ReturnType<typeof vi.fn> } | null;
} = { value: null };
vi.mock("@/contexts/WorkspaceNavigationContext", () => ({
	useWorkspaceNavigation: () => workspaceNavigationRef.value,
}));
vi.mock("@/components/layout/Header", () => ({
	Header: ({ leading }: { leading?: React.ReactNode }) => (
		<header data-marker="compact-header">{leading}</header>
	),
}));

// Store state ChatLayout reads from.
const storeState = {
	activeConversationId: null as string | null,
	setActiveConversation: vi.fn(),
};

vi.mock("@/stores/chatStore", () => ({
	useChatStore: <T,>(selector: (s: typeof storeState) => T) =>
		selector(storeState),
}));

// Hooks: stub to return predictable data.
const conversationRef: { data: Record<string, unknown> | undefined } = {
	data: undefined,
};
vi.mock("@/hooks/useChat", () => ({
	useConversation: () => ({ data: conversationRef.data, isLoading: !!storeState.activeConversationId && !conversationRef.data }),
}));

const mediaQueryState = {
	matches: true,
};

vi.mock("@/hooks/useMediaQuery", () => ({
	useMediaQuery: () => mediaQueryState.matches,
}));

import { ChatLayout } from "./ChatLayout";

beforeEach(() => {
	localStorage.clear();
	mediaQueryState.matches = true;
	storeState.activeConversationId = null;
	storeState.setActiveConversation.mockReset();
	conversationRef.data = undefined;
	workspaceNavigationRef.value = null;
});

describe("ChatLayout — composition", () => {
	it("renders both the sidebar and the chat window", () => {
		const { container } = renderWithProviders(<ChatLayout />);
		expect(
			container.querySelector('[data-marker="sidebar"]'),
		).not.toBeNull();
		expect(
			container.querySelector('[data-marker="window"]'),
		).not.toBeNull();
		expect(screen.getByText("no-convo|no-agent|false")).toBeInTheDocument();
		expect(container.querySelector('[data-marker="spaces-nav"]')).not.toBeNull();
	});

	it("uses the compact application header when workspace navigation is available", () => {
		workspaceNavigationRef.value = { openMobileNavigation: vi.fn() };
		renderWithProviders(<ChatLayout />);

		expect(
			screen.getByRole("banner").getAttribute("data-marker"),
		).toBe("compact-header");
		expect(screen.getByText("Chat")).toBeInTheDocument();
		expect(
			screen.getByText("no-convo|no-agent|false").parentElement?.querySelector(
				'[data-marker="start-work-list"]',
			),
		).not.toBeNull();
	});

	it("seeds the active conversation from initialConversationId prop", () => {
		renderWithProviders(<ChatLayout initialConversationId="c-99" />);
		expect(storeState.setActiveConversation).toHaveBeenCalledWith("c-99");
	});

	it("replaces a stale active conversation when a deep link changes", () => {
		storeState.activeConversationId = "c-old";
		renderWithProviders(<ChatLayout initialConversationId="c-new" />);
		expect(storeState.setActiveConversation).toHaveBeenCalledWith("c-new");
	});

	it("renders the conversation title in the header when one is active", () => {
		storeState.activeConversationId = "c-1";
		conversationRef.data = {
			title: "My Chat",
			agent_name: "SupportBot",
		};

		renderWithProviders(<ChatLayout />);

		// Title appears in the header H1.
		expect(
			screen.getByRole("heading", { level: 1, name: "My Chat" }),
		).toBeInTheDocument();
		// Subtitle is the agent name.
		expect(screen.getByText(/with supportbot/i)).toBeInTheDocument();
	});

	it("waits for access before allowing input on a deep link", () => {
		storeState.activeConversationId = "c-1";
		const { container, rerender } = renderWithProviders(<ChatLayout initialConversationId="c-1" />);
		const window = container.querySelector('[data-marker="window"]');
		expect(window).toHaveAttribute("data-read-only", "true");
		conversationRef.data = { read_only: false };
		rerender(<ChatLayout initialConversationId="c-1" />);
		expect(window).toHaveAttribute("data-read-only", "false");
	});

	it("identifies the shared conversation source in the header", () => {
		storeState.activeConversationId = "c-1";
		conversationRef.data = { title: "Take a look?", read_only: true, source_label: "Discord DM" };
		renderWithProviders(<ChatLayout />);
		expect(screen.getByText("Discord DM")).toBeVisible();
		expect(screen.getByText("Read Only")).toBeVisible();
	});

	it("forwards agent name to ChatWindow", () => {
		storeState.activeConversationId = "c-1";
		conversationRef.data = { title: "Title", agent_name: "DevBot" };

		renderWithProviders(<ChatLayout />);

		// Stubbed ChatWindow renders `${conversationId}|${agentName}`.
		expect(screen.getByText("c-1|DevBot|false")).toBeInTheDocument();
	});

	it("uses a text-only composer for specialist conversations", () => {
		storeState.activeConversationId = "c-1";
		conversationRef.data = { channel: "specialist" };

		renderWithProviders(<ChatLayout />);

		expect(screen.getByText("c-1|no-agent|true")).toBeInTheDocument();
	});

	it("allows desktop artifacts navigation to be reopened", async () => {
		const { user } = renderWithProviders(<ChatLayout view="artifacts" />);
		await user.click(
			screen.getByRole("button", { name: "Close chat sidebar" }),
		);
		expect(
			screen.queryByRole("complementary", { name: "Chat navigation" }),
		).not.toBeInTheDocument();
		await user.click(
			screen.getByRole("button", { name: "Open chat sidebar" }),
		);
		expect(
			screen.getByRole("complementary", { name: "Chat navigation" }),
		).toBeInTheDocument();
	});

	it("resizes the desktop sidebar with the keyboard and persists its width", async () => {
		const { user, unmount } = renderWithProviders(<ChatLayout />);
		const navigation = screen.getByRole("complementary", {
			name: "Chat navigation",
		});
		const resizeHandle = screen.getByRole("separator", {
			name: "Resize chat sidebar",
		});

		expect(navigation).toHaveStyle({ width: "320px" });
		resizeHandle.focus();
		await user.keyboard("{ArrowRight}");

		expect(navigation).toHaveStyle({ width: "336px" });
		expect(resizeHandle).toHaveAttribute("aria-valuenow", "336");
		expect(localStorage.getItem("bifrost.chat-sidebar-width.desktop")).toBe(
			"336",
		);

		await user.keyboard("{End}");
		expect(navigation).toHaveStyle({ width: "480px" });
		await user.keyboard("{Home}");
		expect(navigation).toHaveStyle({ width: "256px" });

		unmount();
		renderWithProviders(<ChatLayout />);
		expect(
			screen.getByRole("complementary", { name: "Chat navigation" }),
		).toHaveStyle({ width: "256px" });
	});

	it("keeps mobile navigation closed until requested", () => {
		mediaQueryState.matches = false;
		renderWithProviders(<ChatLayout />);
		expect(
			screen.getByRole("button", { name: "Open chat sidebar" }),
		).toBeInTheDocument();
		expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
		expect(
			screen.queryByRole("separator", { name: "Resize chat sidebar" }),
		).not.toBeInTheDocument();
		expect(screen.getByText("no-convo|no-agent|false")).toBeInTheDocument();
	});

	it("closes mobile navigation on selection and restores trigger focus", async () => {
		mediaQueryState.matches = false;
		const { user } = renderWithProviders(<ChatLayout />);
		const trigger = screen.getByRole("button", {
			name: "Open chat sidebar",
		});
		await user.click(trigger);
		expect(
			screen.getByRole("dialog", { name: "Chat navigation" }),
		).toBeInTheDocument();
		await user.click(
			screen.getByRole("button", { name: "Mock select conversation" }),
		);
		expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
		expect(trigger).toHaveFocus();
	});

	it("supports Escape from mobile artifact navigation", async () => {
		mediaQueryState.matches = false;
		const { user } = renderWithProviders(<ChatLayout view="artifacts" />);
		const trigger = screen.getByRole("button", {
			name: "Open chat sidebar",
		});
		await user.click(trigger);
		expect(
			screen.getByRole("dialog", { name: "Chat navigation" }),
		).toBeInTheDocument();
		await user.keyboard("{Escape}");
		expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
		expect(trigger).toHaveFocus();
	});
});
