import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ConnectionToolCatalog } from "./ConnectionToolCatalog";

it("marks a changed input contract for explicit approval before enabling it", async () => {
	const onChange = vi.fn();
	const user = userEvent.setup();
	render(
		<ConnectionToolCatalog
			tools={[
				{
					id: "tool-1",
					tool_name: "search_records",
					enabled: false,
					disabled_reason:
						"Tool input contract changed; admin approval required",
					tool_schema: {
						inputSchema: {
							type: "object",
							properties: {
								include_archived: { type: "boolean" },
							},
						},
					},
				},
			]}
			enabledMap={{}}
			onChange={onChange}
		/>,
	);

	expect(screen.getByText("Review Required")).toBeVisible();
	expect(
		screen.getByText(/select each approved tool and save/i),
	).toBeVisible();
	expect(
		screen.getByText(
			"Tool input contract changed; admin approval required",
		),
	).toBeVisible();
	expect(
		screen.getByLabelText("Input contract for search_records"),
	).toHaveTextContent("include_archived");

	await user.click(screen.getByRole("checkbox", { name: "search_records" }));
	expect(onChange).toHaveBeenCalledWith("tool-1", true);
});
