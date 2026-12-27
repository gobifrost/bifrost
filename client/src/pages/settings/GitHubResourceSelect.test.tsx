import { it, expect, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { GitHubResourceSelect } from "./GitHubResourceSelect";
it("keeps the closed value on one line and shows details in the menu", async () => {
	const { user } = renderWithProviders(
		<GitHubResourceSelect
			id="repo"
			placeholder="Choose"
			options={[{ value: "1", label: "Catalog", detail: "Private" }]}
			value="1"
			onChange={vi.fn()}
		/>,
	);
	const trigger = screen.getByRole("combobox");
	expect(trigger).toHaveTextContent("Catalog");
	expect(trigger).not.toHaveTextContent("Private");
	await user.click(trigger);
	expect(
		await screen.findByRole("option", { name: /Catalog.*Private/ }),
	).toBeVisible();
});
