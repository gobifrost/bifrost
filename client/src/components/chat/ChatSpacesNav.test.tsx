import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, renderWithProviders, screen, within } from "@/test-utils";

const selection = {
	selectedSpaceId: null as string | null,
	selectSpace: vi.fn(),
	spaces: [
		{
			id: "space-1",
			name: "Client onboarding",
			appearance: "folder",
			created_at: "2026-12-01T00:00:00Z",
			updated_at: "2026-12-01T00:00:00Z",
		},
	],
	createSpace: vi.fn(),
	renameSpace: vi.fn(),
	deleteSpace: vi.fn(),
	isLoading: false,
};

vi.mock("./useChatSpaces", () => ({
	useChatSpaces: () => selection,
	useChatSpaceSelection: () => selection,
}));

import { ChatSpacesNav } from "./ChatSpacesNav";

function renderChatSpaces(onNewChat = vi.fn()) {
	return {
		...renderWithProviders(<ChatSpacesNav onNewChat={onNewChat} />),
		onNewChat,
	};
}

beforeEach(() => {
	selection.selectedSpaceId = null;
	selection.selectSpace.mockReset();
	selection.createSpace.mockReset();
	selection.renameSpace.mockReset();
	selection.deleteSpace.mockReset();
	selection.createSpace.mockResolvedValue({ id: "space-2" });
});

describe("ChatSpacesNav", () => {
	it("lets people select a space or restore unfiltered chats", async () => {
		const { user } = renderChatSpaces();

		await user.click(
			screen.getByRole("button", { name: "Client onboarding" }),
		);
		expect(selection.selectSpace).toHaveBeenCalledWith("space-1");

		await user.click(screen.getByRole("button", { name: "All Chats" }));
		expect(selection.selectSpace).toHaveBeenLastCalledWith(null);
	});

	it("keeps the All Chats scope selection quiet beside active conversations", () => {
		renderChatSpaces();

		const allChats = screen.getByRole("button", { name: "All Chats" });
		expect(allChats).toHaveClass("bg-muted/60", "text-muted-foreground");
		expect(allChats).not.toHaveClass("bg-primary/10");
	});

	it("uses the shared understated section-heading treatment", () => {
		renderChatSpaces();

		expect(screen.getByRole("button", { name: "Spaces" })).toHaveClass(
			"text-xs",
			"font-semibold",
			"text-muted-foreground",
		);
	});

	it("toggles an already-selected space back to all chats", async () => {
		selection.selectedSpaceId = "space-1";
		const { user } = renderChatSpaces();

		await user.click(
			screen.getByRole("button", { name: "Client onboarding" }),
		);
		expect(selection.selectSpace).toHaveBeenCalledWith(null);
	});

	it("can collapse the spaces list", async () => {
		const { user } = renderChatSpaces();
		const toggle = screen.getByRole("button", { name: "Spaces" });

		await user.click(toggle);
		expect(toggle).toHaveAttribute("aria-expanded", "false");
		expect(screen.queryByRole("button", { name: "All Chats" })).toBeNull();
	});

	it("creates a space and immediately selects it", async () => {
		const { user } = renderChatSpaces();
		await user.click(screen.getByRole("button", { name: "Create Space" }));

		const dialog = screen.getByRole("dialog", { name: "Create Space" });
		await user.type(within(dialog).getByLabelText("Name"), "Escalations");
		await user.click(
			within(dialog).getByRole("button", { name: "Development" }),
		);
		await user.click(
			within(dialog).getByRole("button", { name: "Create" }),
		);

		expect(selection.createSpace).toHaveBeenCalledWith({
			name: "Escalations",
			appearance: "development",
		});
		expect(selection.selectSpace).toHaveBeenCalledWith("space-2");
	});

	it("updates only appearance when editing a space without renaming it", async () => {
		const { user } = renderChatSpaces();
		fireEvent.contextMenu(
			screen.getByRole("button", { name: "Client onboarding" }),
		);
		await user.click(screen.getByRole("menuitem", { name: "Edit Space" }));

		const dialog = screen.getByRole("dialog", { name: "Edit Space" });
		await user.click(
			within(dialog).getByRole("button", { name: "Service" }),
		);
		await user.click(within(dialog).getByRole("button", { name: "Save" }));

		expect(selection.renameSpace).toHaveBeenCalledWith("space-1", {
			appearance: "service",
		});
	});

	it("deletes the selected space and restores all chats", async () => {
		selection.selectedSpaceId = "space-1";
		const { user } = renderChatSpaces();

		const space = screen.getByRole("button", { name: "Client onboarding" });
		fireEvent.contextMenu(space);
		await user.click(
			screen.getByRole("menuitem", { name: "Delete Space" }),
		);
		expect(
			screen.getByRole("alertdialog", { name: "Delete Space?" }),
		).toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: "Delete Space" }));

		expect(selection.deleteSpace).toHaveBeenCalledWith("space-1");
		expect(selection.selectSpace).toHaveBeenLastCalledWith(null);
	});

	it("opens the focused space menu with the keyboard", async () => {
		const { user } = renderChatSpaces();
		const space = screen.getByRole("button", { name: "Client onboarding" });

		space.focus();
		await user.keyboard("{Shift>}{F10}{/Shift}");

		expect(
			screen.getByRole("menuitem", { name: "Edit Space" }),
		).toBeInTheDocument();
	});

	it("starts a new chat in the context menu's space", async () => {
		const { user, onNewChat } = renderChatSpaces();
		fireEvent.contextMenu(
			screen.getByRole("button", { name: "Client onboarding" }),
		);

		await user.click(
			screen.getByRole("menuitem", { name: "New Chat in Space" }),
		);

		expect(selection.selectSpace).toHaveBeenCalledWith("space-1");
		expect(onNewChat).toHaveBeenCalledOnce();
	});
});
