/**
 * Component tests for WorkflowSidebar.
 *
 * We mock the usage-stats query so the sidebar can render without a backend.
 * Focus is on the Orphaned filter toggle added in this PR — it should call
 * back on click and surface in the active-filter chip.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { WorkflowSidebar } from "./WorkflowSidebar";

const query = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api-client", () => ({ $api: { useQuery: () => query() } }));
beforeEach(() => query.mockReturnValue({ data: { forms: [], apps: [], agents: [] }, isLoading: false }));

function renderSidebar(overrides: Record<string, unknown> = {}) {
	const onCategorySelect = vi.fn();
	const onFormSelect = vi.fn();
	const onAppSelect = vi.fn();
	const onAgentSelect = vi.fn();
	const onEndpointFilterChange = vi.fn();
	const onOrphanedFilterChange = vi.fn();

	const utils = renderWithProviders(
		<WorkflowSidebar
			categories={[]}
			categoriesLoading={false}
			selectedCategory={null}
			selectedFormId={null}
			selectedAppId={null}
			selectedAgentId={null}
			endpointFilter={false}
			orphanedFilter={false}
			onCategorySelect={onCategorySelect}
			onFormSelect={onFormSelect}
			onAppSelect={onAppSelect}
			onAgentSelect={onAgentSelect}
			onEndpointFilterChange={onEndpointFilterChange}
			onOrphanedFilterChange={onOrphanedFilterChange}
			{...overrides}
		/>,
	);

	return {
		...utils,
		onCategorySelect,
		onOrphanedFilterChange,
		onEndpointFilterChange,
	};
}

describe("WorkflowSidebar — Categories", () => {
	const categories = [
		{ name: "Billing", count: 3 },
		{ name: "Security", count: 0 },
	];

	it("lists categories with their counts and selects one by name", async () => {
		const { user, onCategorySelect } = renderSidebar({ categories });

		await user.click(screen.getByRole("button", { name: "Billing 3" }));

		expect(onCategorySelect).toHaveBeenCalledWith("Billing");
		expect(
			screen.getByRole("button", { name: "Security 0" }),
		).toHaveAttribute("aria-pressed", "false");
	});

	it("clears the category when the selected one is clicked again", async () => {
		const { user, onCategorySelect } = renderSidebar({
			categories,
			selectedCategory: "Billing",
		});

		await user.click(screen.getByRole("button", { name: "Billing 3" }));

		expect(onCategorySelect).toHaveBeenCalledWith(null);
	});
});

describe("WorkflowSidebar — Orphaned filter", () => {
	it("calls onOrphanedFilterChange(true) when clicked while off", async () => {
		const { user, onOrphanedFilterChange } = renderSidebar();

		await user.click(screen.getByRole("button", { name: /orphaned/i }));

		expect(onOrphanedFilterChange).toHaveBeenCalledWith(true);
	});

	it("calls onOrphanedFilterChange(false) when clicked while on", async () => {
		const { user, onOrphanedFilterChange } = renderSidebar({
			orphanedFilter: true,
		});

		await user.click(screen.getByRole("button", { name: /orphaned/i }));

		expect(onOrphanedFilterChange).toHaveBeenCalledWith(false);
	});

	it("surfaces 'Orphaned' in the active-filter chip when the toggle is on", () => {
		renderSidebar({ orphanedFilter: true });

		expect(screen.getByText(/filtering by/i)).toBeInTheDocument();
		// The chip renders "Orphaned" as the filter name.
		expect(screen.getAllByText("Orphaned").length).toBeGreaterThan(0);
	});

	it("Clear button resets the orphaned filter alongside others", async () => {
		const { user, onOrphanedFilterChange, onEndpointFilterChange } =
			renderSidebar({ orphanedFilter: true, endpointFilter: true });

		await user.click(screen.getByRole("button", { name: /clear/i }));

		expect(onOrphanedFilterChange).toHaveBeenCalledWith(false);
		expect(onEndpointFilterChange).toHaveBeenCalledWith(false);
	});
});

it("shows usage-query recovery without claiming no entities exist", async () => {
	const refetch = vi.fn();
	query.mockReturnValue({ isError: true, isLoading: false, refetch });
	const { user } = renderSidebar();
	expect(screen.getByRole("alert")).toHaveTextContent("Could not load workflow usage filters.");
	expect(screen.queryByText(/No forms found/i)).not.toBeInTheDocument();
	await user.click(screen.getByRole("button", { name: "Retry usage filters" }));
	expect(refetch).toHaveBeenCalledOnce();
});
