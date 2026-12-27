import { expect, it } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { ChatSource } from "./ChatSource";

it.each(["Discord DM", "Teams Channel", "Public Ticket", "Custom Chat"])(
	"identifies %s and the access level without depending on color",
	(label) => {
		renderWithProviders(<ChatSource source={{ source_label: label }} />);
		expect(screen.getByText(label)).toBeVisible();
		expect(screen.getByText("Read Only")).toBeVisible();
	},
);

it("uses the saved icon and color independently of the source wording", () => {
	const { rerender } = renderWithProviders(
		<ChatSource
			source={{
				source_label: "Discord DM",
				source_icon: "mail",
				source_color: "amber",
			}}
		/>,
	);
	const mark = screen.getByText("Discord DM").parentElement;
	expect(mark).toHaveClass("text-warning");
	expect(mark?.querySelector("svg")).toHaveClass("lucide-mail");
	rerender(
		<ChatSource
			source={{
				source_label: "New wording",
				source_icon: "mail",
				source_color: "amber",
			}}
		/>,
	);
	expect(mark?.querySelector("svg")).toHaveClass("lucide-mail");
});
