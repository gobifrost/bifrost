import { expect, it } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { useChatSidebarSections } from "./useChatSidebarSections";

function Sections() {
	const { recentsOpen, toggleRecents } = useChatSidebarSections();
	return (
		<button
			type="button"
			aria-pressed={recentsOpen}
			onClick={toggleRecents}
		>
			Recents
		</button>
	);
}

it("persists the recents visibility preference", async () => {
	localStorage.clear();
	const { user, unmount } = renderWithProviders(<Sections />);
	const button = screen.getByRole("button", { name: "Recents" });

	expect(button).toHaveAttribute("aria-pressed", "true");
	await user.click(button);
	expect(button).toHaveAttribute("aria-pressed", "false");
	unmount();

	renderWithProviders(<Sections />);
	expect(screen.getByRole("button", { name: "Recents" })).toHaveAttribute(
		"aria-pressed",
		"false",
	);
});
