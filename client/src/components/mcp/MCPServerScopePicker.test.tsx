import { expect, it, vi } from "vitest";

import { renderWithProviders, screen } from "@/test-utils";
import { MCPServerScopePicker } from "./MCPServerScopePicker";

it("filters a long advertised scope list without selecting every permission", async () => {
	const onChange = vi.fn();
	const advertisedScopes = Array.from(
		{ length: 42 },
		(_, index) => `atlassian:scope:${index + 1}`,
	);
	const { user } = renderWithProviders(
		<MCPServerScopePicker
			advertisedScopes={advertisedScopes}
			requestedScopes={[]}
			onChange={onChange}
		/>,
	);

	expect(screen.getByText(/42 provider permissions available/)).toBeVisible();
	expect(screen.getByLabelText("Filter provider permissions")).toBeVisible();
	expect(
		screen.getByRole("checkbox", {
			name: "Request scope atlassian:scope:1",
		}),
	).not.toBeChecked();

	await user.type(
		screen.getByLabelText("Filter provider permissions"),
		":42",
	);
	expect(
		screen.getByRole("checkbox", {
			name: "Request scope atlassian:scope:42",
		}),
	).toBeVisible();
	expect(
		screen.queryByRole("checkbox", {
			name: "Request scope atlassian:scope:1",
		}),
	).not.toBeInTheDocument();
	await user.click(
		screen.getByRole("checkbox", {
			name: "Request scope atlassian:scope:42",
		}),
	);
	expect(onChange).toHaveBeenCalledWith(["atlassian:scope:42"]);
});

it("keeps spaces while an administrator types additional requested scopes", async () => {
	const onChange = vi.fn();
	const { user } = renderWithProviders(
		<MCPServerScopePicker
			advertisedScopes={[]}
			requestedScopes={[]}
			onChange={onChange}
		/>,
	);
	const additionalScopes = screen.getByLabelText(
		"Additional Requested Scopes",
	);
	await user.type(additionalScopes, "read write");

	expect(additionalScopes).toHaveValue("read write");
	expect(onChange).toHaveBeenLastCalledWith(["read", "write"]);
});
