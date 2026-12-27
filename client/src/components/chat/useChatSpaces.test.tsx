import { describe, expect, it } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import {
	ChatSpaceSelectionProvider,
	useChatSpaceSelection,
} from "./useChatSpaces";

function SelectionHarness() {
	const { selectedSpaceId, selectSpace } = useChatSpaceSelection();
	return (
		<>
			<output>{selectedSpaceId ?? "all"}</output>
			<button type="button" onClick={() => selectSpace("space-1")}>
			Select space
			</button>
			<button type="button" onClick={() => selectSpace(null)}>
			Show all
			</button>
		</>
	);
}

describe("useChatSpaceSelection", () => {
	it("shares a selected space and restores unfiltered chats", async () => {
		const { user } = renderWithProviders(
			<ChatSpaceSelectionProvider>
				<SelectionHarness />
			</ChatSpaceSelectionProvider>,
		);

		expect(screen.getByText("all")).toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: "Select space" }));
		expect(screen.getByText("space-1")).toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: "Show all" }));
		expect(screen.getByText("all")).toBeInTheDocument();
	});
});
