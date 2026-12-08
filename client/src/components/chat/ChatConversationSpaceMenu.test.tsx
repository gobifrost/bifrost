import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";

const directory = {
	spaces: [
		{
			id: "space-1",
			name: "Client onboarding",
			created_at: "2026-12-01T00:00:00Z",
			updated_at: "2026-12-01T00:00:00Z",
		},
	],
	moveConversation: vi.fn(),
	isLoading: false,
	isMoving: false,
};

vi.mock("./useChatSpaces", () => ({
	useChatSpaces: () => directory,
}));

import { ChatConversationSpaceMenu } from "./ChatConversationSpaceMenu";

beforeEach(() => {
	directory.moveConversation.mockReset();
});

describe("ChatConversationSpaceMenu", () => {
	it("moves the active chat into a selected private space", async () => {
		const { user } = renderWithProviders(
			<ChatConversationSpaceMenu conversationId="chat-1" spaceId={null} />,
		);

		await user.click(
			screen.getByRole("button", { name: "Move chat to space" }),
		);
		await user.click(
			screen.getByRole("menuitem", { name: "Client onboarding" }),
		);

		expect(directory.moveConversation).toHaveBeenCalledWith({
			conversationId: "chat-1",
			spaceId: "space-1",
		});
	});
});
