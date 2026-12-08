import { describe, expect, it, vi, beforeEach } from "vitest";
import { Route, Routes, useLocation } from "react-router-dom";
import { renderWithProviders, screen } from "@/test-utils";

const paramsRef: { conversationId?: string } = {};
const storeState = {
	setActiveConversation: vi.fn(),
	reset: vi.fn(),
};

vi.mock("react-router-dom", async () => {
	const actual =
		await vi.importActual<typeof import("react-router-dom")>(
			"react-router-dom",
		);
	return {
		...actual,
		useParams: () => paramsRef,
		Link: ({ children }: { children: React.ReactNode }) => (
			<a>{children}</a>
		),
	};
});

vi.mock("@/stores/chatStore", () => ({
	useChatStore: <T,>(selector: (state: typeof storeState) => T) =>
		selector(storeState),
}));

vi.mock("@/hooks/useChatAvailability", () => ({
	useChatAvailability: () => ({
		isConfigured: true,
		isPlatformAdmin: true,
		isLoading: false,
	}),
}));

vi.mock("@/components/chat", () => ({
	ChatLayout: ({
		initialConversationId,
	}: {
		initialConversationId?: string;
	}) => <div>{initialConversationId ?? "blank-chat"}</div>,
}));
vi.mock("@/components/chat/useChatSpaces", () => ({
	ChatSpaceSelectionBoundary: ({ children }: { children: React.ReactNode }) => children,
}));

import { Chat } from "./Chat";

beforeEach(() => {
	paramsRef.conversationId = undefined;
	storeState.setActiveConversation.mockReset();
	storeState.reset.mockReset();
});

describe("Chat page route state", () => {
	it("resolves a saved task URL to the child thread and keeps the receipt anchor", async () => {
		const target = "4609dc85-1e53-4f7a-ad01-a0fa2081be31";
		function Destination() {
			const location = useLocation();
			return <output>{location.pathname + location.hash}</output>;
		}
		renderWithProviders(
			<Routes>
				<Route path="/chat/parent" element={<Chat />} />
				<Route path="/chat/:id" element={<Destination />} />
			</Routes>,
			{ initialEntries: [`/chat/parent?work-preview=1&task=${target}#chat-message-receipt`] },
		);
		expect(await screen.findByText(`/chat/${target}#chat-message-receipt`)).toBeInTheDocument();
		expect(storeState.setActiveConversation).not.toHaveBeenCalled();
	});

	it("sets active conversation when the route has an id", () => {
		paramsRef.conversationId = "c-1";

		renderWithProviders(<Chat />);

		expect(storeState.setActiveConversation).toHaveBeenCalledWith("c-1");
	});

	it("clears stale active conversation when the route is /chat", () => {
		renderWithProviders(<Chat />);

		expect(storeState.setActiveConversation).toHaveBeenCalledWith(null);
	});
});
