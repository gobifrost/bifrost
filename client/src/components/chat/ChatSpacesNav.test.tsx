import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen, within } from "@/test-utils";

const selection = {
	selectedSpaceId: null as string | null,
	selectSpace: vi.fn(),
	spaces: [
		{
			id: "space-1",
			name: "Client onboarding",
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
		const { user } = renderWithProviders(<ChatSpacesNav />);

		await user.click(screen.getByRole("button", { name: "Client onboarding" }));
		expect(selection.selectSpace).toHaveBeenCalledWith("space-1");

		await user.click(screen.getByRole("button", { name: "All Chats" }));
		expect(selection.selectSpace).toHaveBeenLastCalledWith(null);
	});

	it("toggles an already-selected space back to all chats", async () => {
		selection.selectedSpaceId = "space-1";
		const { user } = renderWithProviders(<ChatSpacesNav />);

		await user.click(screen.getByRole("button", { name: "Client onboarding" }));
		expect(selection.selectSpace).toHaveBeenCalledWith(null);
	});

	it("can collapse the spaces list", async () => {
		const { user } = renderWithProviders(<ChatSpacesNav />);
		const toggle = screen.getByRole("button", { name: "Spaces" });

		await user.click(toggle);
		expect(toggle).toHaveAttribute("aria-expanded", "false");
		expect(screen.queryByRole("button", { name: "All Chats" })).toBeNull();
	});

	it("creates a space and immediately selects it", async () => {
		const { user } = renderWithProviders(<ChatSpacesNav />);
		await user.click(screen.getByRole("button", { name: "Create Space" }));

		const dialog = screen.getByRole("dialog", { name: "Create Space" });
		await user.type(within(dialog).getByLabelText("Name"), "Escalations");
		await user.click(within(dialog).getByRole("button", { name: "Create" }));

		expect(selection.createSpace).toHaveBeenCalledWith("Escalations");
		expect(selection.selectSpace).toHaveBeenCalledWith("space-2");
	});

	it("deletes the selected space and restores all chats", async () => {
		selection.selectedSpaceId = "space-1";
		const { user } = renderWithProviders(<ChatSpacesNav />);

		await user.click(
			screen.getByRole("button", { name: "Actions for Client onboarding" }),
		);
		await user.click(screen.getByRole("menuitem", { name: "Delete Space" }));
		await user.click(screen.getByRole("button", { name: "Delete Space" }));

		expect(selection.deleteSpace).toHaveBeenCalledWith("space-1");
		expect(selection.selectSpace).toHaveBeenLastCalledWith(null);
	});
});
