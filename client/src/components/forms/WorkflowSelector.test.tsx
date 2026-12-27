/**
 * Component tests for WorkflowSelector.
 *
 * Covers loading/error states, search, that global workflows sort to the top,
 * and clearing the selection. Uses the $api mock pattern from shared tests.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";

// $api.useQuery is our seam for fetching workflows.
const mockUseQuery = vi.fn();
vi.mock("@/lib/api-client", () => ({
	$api: {
		useQuery: (...args: unknown[]) => mockUseQuery(...args),
	},
	authFetch: vi.fn(),
}));

import { WorkflowSelector } from "./WorkflowSelector";

beforeEach(() => {
	mockUseQuery.mockReset();
});

describe("WorkflowSelector — loading / error", () => {
	it("renders a loading indicator while fetching", () => {
		mockUseQuery.mockReturnValue({
			data: undefined,
			isLoading: true,
			error: null,
		});

		renderWithProviders(
			<WorkflowSelector value={undefined} onChange={vi.fn()} />,
		);

		expect(screen.getByText(/loading workflows/i)).toBeInTheDocument();
	});

	it("renders an error row if the query errors", () => {
		mockUseQuery.mockReturnValue({
			data: undefined,
			isLoading: false,
			error: new Error("boom"),
		});

		renderWithProviders(
			<WorkflowSelector value={undefined} onChange={vi.fn()} />,
		);

		expect(
			screen.getByText(/failed to load workflows/i),
		).toBeInTheDocument();
	});
});

describe("WorkflowSelector — listing & selection", () => {
	it("keeps a long selected workflow name on one truncated line", () => {
		const name =
			"Active Directory user audit with an exceptionally long display name";
		mockUseQuery.mockReturnValue({
			data: [{ id: "wf-long", name, organization_id: null }],
			isLoading: false,
			error: null,
		});

		renderWithProviders(
			<WorkflowSelector value="wf-long" onChange={vi.fn()} />,
		);

		expect(screen.getByRole("combobox")).toHaveClass("h-11");
		expect(screen.getByText(name)).toHaveClass("truncate");
	});

	it("renders the currently-selected workflow name in the trigger", () => {
		mockUseQuery.mockReturnValue({
			data: [
				{ id: "wf-1", name: "Create User", organization_id: null },
				{ id: "wf-2", name: "Disable User", organization_id: "org-1" },
			],
			isLoading: false,
			error: null,
		});

		renderWithProviders(
			<WorkflowSelector value="wf-2" onChange={vi.fn()} />,
		);

		expect(screen.getByText("Disable User")).toBeInTheDocument();
	});

	it("lists global workflows first and clears the selection", async () => {
		const onChange = vi.fn();
		mockUseQuery.mockReturnValue({
			data: [
				{ id: "wf-1", name: "Archive", organization_id: "org-1" },
				{ id: "wf-2", name: "Zebra", organization_id: null },
			],
			isLoading: false,
			error: null,
		});

		const { user } = renderWithProviders(
			<WorkflowSelector value="wf-1" onChange={onChange} />,
		);
		await user.click(screen.getByRole("combobox"));

		expect(
			screen.getAllByRole("option").map((option) => option.textContent),
		).toEqual(["Clear selection", "Zebra", "Archive"]);
		await user.click(
			screen.getByRole("option", { name: "Clear selection" }),
		);
		expect(onChange).toHaveBeenCalledWith(undefined);
	});

	it("searches the complete workflow list by name and description", async () => {
		mockUseQuery.mockReturnValue({
			data: [
				...Array.from({ length: 20 }, (_, index) => ({
					id: `wf-${index}`,
					name: `Workflow ${String(index).padStart(2, "0")}`,
					description: "Routine automation",
					organization_id: null,
				})),
				{
					id: "wf-sharepoint-audit",
					name: "SharePoint Site Audit",
					description: "Reviews site permissions",
					organization_id: null,
				},
				{
					id: "wf-archive-library",
					name: "Archive Document Library",
					description: "Moves completed files from SharePoint",
					organization_id: null,
				},
			],
			isLoading: false,
			error: null,
		});

		const { user } = renderWithProviders(
			<WorkflowSelector value={undefined} onChange={vi.fn()} />,
		);

		await user.click(
			screen.getByRole("combobox", { name: "Select a workflow" }),
		);
		await user.type(
			screen.getByPlaceholderText("Search workflows..."),
			"sharepoint",
		);

		expect(
			screen.getByRole("option", { name: /SharePoint Site Audit/ }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("option", { name: /Archive Document Library/ }),
		).toBeInTheDocument();
		expect(
			screen.queryByRole("option", { name: /Workflow 19/ }),
		).not.toBeInTheDocument();
	});
});

it("retries failed workflow reads", async () => {
	const refetch = vi.fn();
	mockUseQuery.mockReturnValue({
		data: undefined,
		isLoading: false,
		error: new Error("offline"),
		refetch,
	});
	const { user } = renderWithProviders(
		<WorkflowSelector value="saved-id" onChange={vi.fn()} />,
	);
	await user.click(screen.getByRole("button", { name: "Retry workflows" }));
	expect(refetch).toHaveBeenCalledTimes(1);
});

it("retains the last loaded selection when refresh fails", () => {
	mockUseQuery.mockReturnValue({
		data: [{ id: "saved-id", name: "Saved workflow" }],
		isLoading: false,
		error: new Error("offline"),
		refetch: vi.fn(),
	});
	renderWithProviders(
		<WorkflowSelector value="saved-id" onChange={vi.fn()} />,
	);
	expect(screen.getByRole("combobox")).toHaveTextContent("Saved workflow");
	expect(screen.getByRole("alert")).toHaveTextContent(
		"Showing the last loaded list",
	);
});
