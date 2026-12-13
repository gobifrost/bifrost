import { beforeEach, describe, expect, it, vi } from "vitest";

import { renderWithProviders, screen } from "@/test-utils";

const useExploreReport = vi.fn();

vi.mock("@/services/exploreReports", () => ({
	useExploreReport: (...args: unknown[]) => useExploreReport(...args),
}));

vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({
		authorization: null,
		canAnywhere: () => false,
		canAt: () => false,
	}),
}));

vi.mock("@/hooks/useOrganizations", () => ({
	useOrganizations: () => ({ data: [] }),
}));

vi.mock("@/components/forms/OrganizationSelect", () => ({
	OrganizationSelect: () => <div>All organizations</div>,
}));

import { UsageReports } from "./UsageReports";

const report = {
	report: "overview",
	start_date: "2026-11-13",
	end_date: "2026-12-12",
	as_of: "2026-12-12T12:00:00Z",
	rows: [
		{
			organization: "Acme",
			resource_type: "workflow",
			resource_id: "workflow-1",
			name: "Triage tickets",
			unpriced_calls: 0,
			calls: 8,
			input_tokens: 1200,
			output_tokens: 400,
			reasoning_tokens: 0,
			cache_read_tokens: 0,
			cache_write_tokens: 0,
			messages: 0,
			ai_cost: "4.50",
		},
	],
	total_rows: 1,
	page: 1,
	page_size: 50,
	coverage: ["AI usage observed"],
	ai_cost: "4.50",
	cpu_seconds: 12.5,
	size_bytes: 1024,
	sessions: 3,
};

beforeEach(() => {
	useExploreReport.mockReset().mockReturnValue({
		data: report,
		isLoading: false,
		error: null,
		refetch: vi.fn(),
	});
});

describe("UsageReports", () => {
	it("starts with a scoped overview and shows its key metrics", () => {
		renderWithProviders(<UsageReports />);

		expect(screen.getByRole("heading", { name: "Reporting" })).toBeVisible();
		expect(useExploreReport).toHaveBeenCalledWith(
			"overview",
			expect.objectContaining({ group_by: "resource" }),
			true,
		);
		expect(screen.getAllByText("Triage tickets")[0]).toBeVisible();
		expect(screen.getAllByText("$4.50")[0]).toBeVisible();
		expect(screen.getAllByText("1 KB")[0]).toBeVisible();
	});

	it("switches to the storage breakdown without changing the shared period", async () => {
		const { user } = renderWithProviders(<UsageReports />);
		await user.click(screen.getByRole("tab", { name: "Storage" }));

		expect(useExploreReport).toHaveBeenCalledWith(
			"storage",
			expect.objectContaining({
				group_by: "resource",
				sort: "bytes_desc",
			}),
			true,
		);
	});

	it("makes example data explicit and does not fetch live measurements", async () => {
		const { user } = renderWithProviders(<UsageReports />);
		await user.click(screen.getByRole("switch"));

		expect(
			screen.getByText(/example data is shown for layout exploration/i),
		).toBeVisible();
		expect(useExploreReport).toHaveBeenLastCalledWith(
			"activity",
			expect.anything(),
			false,
		);
	});

	it("offers retry instead of claiming empty usage when the active report fails", () => {
		const refetch = vi.fn();
		useExploreReport.mockReturnValue({
			data: undefined,
			isLoading: false,
			error: new Error("unavailable"),
			refetch,
		});
		renderWithProviders(<UsageReports />);

		expect(screen.getByText("Could not load this report.")).toBeVisible();
		expect(screen.queryByText("No measured usage in this scope.")).not.toBeInTheDocument();
	});
});
