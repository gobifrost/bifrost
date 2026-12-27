import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { HmacSecretList, type HmacSecretSummary } from "./HmacSecretList";

it("keeps failures distinct from empty data and retains records during refresh", async () => {
	const user = userEvent.setup();
	const props = { loading: false, error: true, onRetry: vi.fn(), onToggle: vi.fn(), onDelete: vi.fn() };
	const secret: HmacSecretSummary = { id: "one", name: "Production integration", is_active: true, signed_field: null, created_at: "2026-09-01" };
	const { rerender } = render(<HmacSecretList {...props} secrets={[]} />);
	expect(screen.queryByText("No embed secrets configured.")).not.toBeInTheDocument();
	await user.click(screen.getByRole("button", { name: "Retry embed secrets" }));
	expect(props.onRetry).toHaveBeenCalledOnce();
	rerender(<HmacSecretList {...props} secrets={[secret]} loading />);
	expect(screen.getByText(secret.name)).toBeInTheDocument();
	expect(screen.getByRole("switch", { name: `${secret.name} active` })).toBeDisabled();
	expect(screen.getByRole("status")).toHaveTextContent("Refreshing embed secrets");
	rerender(<HmacSecretList {...props} secrets={[secret]} error={false} />);
	const toggle = screen.getByRole("switch", { name: `${secret.name} active` });
	expect(toggle).toBeChecked();
	expect(screen.getByText("Active")).toBeInTheDocument();
	await user.click(toggle);
	await user.click(
		screen.getByRole("button", { name: `More actions for ${secret.name}` }),
	);
	await user.click(
		screen.getByRole("menuitem", {
			name: `Delete ${secret.name}`,
		}),
	);
	expect(props.onToggle).toHaveBeenCalledWith(secret);
	expect(props.onDelete).toHaveBeenCalledWith(secret);
});

it("labels each secret by the fields it signs", () => {
	const base = { is_active: true, created_at: "2026-09-01" };
	render(
		<HmacSecretList
			loading={false}
			error={false}
			onRetry={vi.fn()}
			onToggle={vi.fn()}
			onDelete={vi.fn()}
			secrets={[
				{ ...base, id: "all", name: "All", signed_field: null },
				{ ...base, id: "one", name: "One", signed_field: "agent_id" },
			]}
		/>,
	);
	expect(screen.getByText("All Fields")).toBeInTheDocument();
	expect(screen.getByText("agent_id")).toBeInTheDocument();
});

it("shows an inactive secret as an unchecked switch and appends the error detail", () => {
	const secret: HmacSecretSummary = { id: "off", name: "Legacy", is_active: false, signed_field: "agent_id", created_at: "2026-09-01" };
	render(<HmacSecretList loading={false} error errorDetail="offline" onRetry={vi.fn()} onToggle={vi.fn()} onDelete={vi.fn()} secrets={[secret]} />);
	expect(screen.getByRole("switch", { name: "Legacy active" })).not.toBeChecked();
	expect(screen.getByText("Inactive")).toBeInTheDocument();
	expect(screen.getByRole("alert")).toHaveTextContent("Embed secrets could not be loaded. offline Showing the last available records.");
});
