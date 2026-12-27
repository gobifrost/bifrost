import type { ReactNode } from "react";
import { describe, expect, it, vi, beforeEach } from "vitest";
import { renderWithProviders, screen, within } from "@/test-utils";
import { ROIReports } from "./ROIReports";

const mockUseAuthorization = vi.fn();
const mockOrganizationScope = vi.fn();
const mockUseMediaQuery = vi.fn();
const mockUseReducedMotion = vi.fn();
const mockUseOrganizations = vi.fn();
const mockUseROISummary = vi.fn();
const mockUseROIByWorkflow = vi.fn();
const mockUseROIByOrganization = vi.fn();
const mockUseROITrends = vi.fn();
const mockDownloadReportCSV = vi.fn();

vi.mock("@/services/authorization", () => ({
	useAuthorization: () => mockUseAuthorization(),
}));

vi.mock("@/hooks/useMediaQuery", () => ({
	useMediaQuery: (...args: unknown[]) => mockUseMediaQuery(...args),
}));

vi.mock("framer-motion", () => ({
	useReducedMotion: () => mockUseReducedMotion(),
}));

vi.mock("@/hooks/useOrganizations", () => ({
	useOrganizations: (...args: unknown[]) => mockUseOrganizations(...args),
}));

vi.mock("@/services/reports", () => ({
	useROISummary: (...args: unknown[]) => mockUseROISummary(...args),
	useROIByWorkflow: (...args: unknown[]) => mockUseROIByWorkflow(...args),
	useROIByOrganization: (...args: unknown[]) =>
		mockUseROIByOrganization(...args),
	useROITrends: (...args: unknown[]) => mockUseROITrends(...args),
}));

vi.mock("@/components/reports/report-csv", () => ({
	downloadReportCSV: (...args: unknown[]) => mockDownloadReportCSV(...args),
}));

vi.mock("@/components/layout/ListPageHeader", () => ({
	ListPageHeader: ({
		title,
		description,
		actions,
	}: {
		title: string;
		description?: string;
		actions?: ReactNode;
	}) => (
		<header>
			<h1>{title}</h1>
			{description && <p>{description}</p>}
			{actions}
		</header>
	),
}));

vi.mock("@/components/forms/OrganizationSelect", () => ({
	OrganizationSelect: (props: Record<string, unknown>) => { mockOrganizationScope(props); return <div data-testid="organization-select" />; },
}));

vi.mock("@/components/ui/date-range-picker", () => ({
	DateRangePicker: () => <div data-testid="date-range-picker" />,
}));

vi.mock("@/components/reports/ReportRecordList", () => ({
	ReportRecordList: ({
		label,
		records,
	}: {
		label: string;
		records: Array<{
			id: string;
			title: ReactNode;
			metrics: Array<{ label: string; value: ReactNode }>;
		}>;
	}) => (
		<section aria-label={label}>
			{records.map((record) => (
				<article key={record.id}>
					<h3>{record.title}</h3>
					{record.metrics.map((metric) => (
						<p key={metric.label}>
							{metric.label}: {metric.value}
						</p>
					))}
				</article>
			))}
		</section>
	),
}));

function makeSummary() {
	return {
		start_date: "2026-08-09",
		end_date: "2026-09-08",
		total_executions: 12,
		successful_executions: 11,
		total_time_saved: 360,
		total_value: 4800,
		time_saved_unit: "minutes",
		value_unit: "USD",
	};
}

function makeWorkflow() {
	return {
		workflows: [
			{
				workflow_id: "wf-1",
				workflow_name: "Ticket Sync",
				execution_count: 7,
				success_count: 7,
				time_saved_per_execution: 30,
				value_per_execution: 125,
				total_time_saved: 210,
				total_value: 875,
			},
		],
		total_workflows: 1,
		time_saved_unit: "minutes",
		value_unit: "USD",
	};
}

function makeTrends() {
	return {
		entries: [],
		granularity: "day",
		time_saved_unit: "minutes",
		value_unit: "USD",
	};
}

function renderPage() {
	return renderWithProviders(<ROIReports />);
}

beforeEach(() => {
	mockUseAuthorization.mockReturnValue({
		canAnywhere: () => true,
		canAt: () => true,
	});
	mockUseMediaQuery.mockReturnValue(false);
	mockUseReducedMotion.mockReturnValue(false);
	mockUseOrganizations.mockReturnValue({ data: [] });
	mockUseROISummary.mockReturnValue({
		data: makeSummary(),
		isLoading: false,
		error: null,
		isFetching: false,
		refetch: vi.fn(),
	});
	mockUseROIByWorkflow.mockReturnValue({
		data: undefined,
		isLoading: false,
		error: null,
		isFetching: false,
		refetch: vi.fn(),
	});
	mockUseROIByOrganization.mockReturnValue({
		data: undefined,
		isLoading: false,
		error: null,
		isFetching: false,
		refetch: vi.fn(),
	});
	mockUseROITrends.mockReturnValue({
		data: makeTrends(),
		isLoading: false,
		error: null,
		isFetching: false,
		refetch: vi.fn(),
	});
});

describe("ROIReports breakdowns", () => {
	const names = (table: HTMLElement) =>
		within(table)
			.getAllByRole("row")
			.slice(1)
			.map((row) => within(row).getAllByRole("cell")[0].textContent);

	beforeEach(() => {
		mockDownloadReportCSV.mockReset();
		const metrics = [
			{
				name: "Beta",
				execution_count: 1200,
				total_time_saved: 61,
				total_value: 0.005,
			},
			{
				name: "Alpha",
				execution_count: 7,
				total_time_saved: 210,
				total_value: 1875.5,
			},
			{
				name: "Gamma",
				execution_count: 30,
				total_time_saved: 90,
				total_value: 40,
			},
		];
		const base = {
			success_count: 1,
			time_saved_per_execution: 1,
			value_per_execution: 1,
		};
		const loaded = {
			isLoading: false,
			error: null,
			isFetching: false,
			refetch: vi.fn(),
		};
		mockUseROIByWorkflow.mockReturnValue({
			...loaded,
			data: {
				...makeWorkflow(),
				workflows: metrics.map(({ name, ...rest }) => ({
					...base,
					...rest,
					workflow_id: name,
					workflow_name: name,
				})),
			},
		});
		mockUseROIByOrganization.mockReturnValue({
			...loaded,
			data: {
				organizations: metrics.map(({ name, ...rest }) => ({
					success_count: 1,
					...rest,
					organization_id: name,
					organization_name: `${name} Org`,
				})),
				time_saved_unit: "minutes",
				value_unit: "USD",
			},
		});
	});

	it("sorts each breakdown independently, highest value first", async () => {
		const { user } = renderPage();
		const [workflows, organizations] = screen.getAllByRole("table");
		expect(names(workflows)).toEqual(["Alpha", "Gamma", "Beta"]);
		expect(names(organizations)).toEqual([
			"Alpha Org",
			"Gamma Org",
			"Beta Org",
		]);

		const executions = within(workflows).getByRole("button", {
			name: "Executions",
		});
		await user.click(executions);
		expect(names(workflows)).toEqual(["Beta", "Gamma", "Alpha"]);
		await user.click(executions);
		expect(names(workflows)).toEqual(["Alpha", "Gamma", "Beta"]);
		expect(
			within(workflows).getByRole("columnheader", { name: "Executions" }),
		).toHaveAttribute("aria-sort", "ascending");

		await user.click(
			within(organizations).getByRole("button", { name: "Organization" }),
		);
		expect(names(organizations)).toEqual([
			"Gamma Org",
			"Beta Org",
			"Alpha Org",
		]);
		expect(names(workflows)).toEqual(["Alpha", "Gamma", "Beta"]);
	});

	it("formats table values and exports unformatted rows in report order", async () => {
		const { user } = renderPage();
		expect(
			within(screen.getAllByRole("table")[0])
				.getAllByRole("cell")
				.slice(0, 4)
				.map((cell) => cell.textContent),
		).toEqual(["Alpha", "7", "3.50", "$1,875.50"]);

		for (const button of screen.getAllByRole("button", {
			name: "Export CSV",
		}))
			await user.click(button);
		const [
			[workflowFile, workflowHeaders, workflowRows],
			[orgFile, orgHeaders, orgRows],
		] = mockDownloadReportCSV.mock.calls;
		expect(workflowFile).toMatch(/^roi-by-workflow-[\d-]+\.csv$/);
		expect(workflowHeaders).toEqual([
			"Workflow Name",
			"Executions",
			"Total Time Saved (hrs)",
			"Total Value",
		]);
		expect(workflowRows).toEqual([
			["Beta", 1200, "1.02", "0.01"],
			["Alpha", 7, "3.50", "1875.50"],
			["Gamma", 30, "1.50", "40.00"],
		]);
		expect(orgFile).toMatch(/^roi-by-organization-[\d-]+\.csv$/);
		expect(orgHeaders[0]).toBe("Organization");
		expect(orgRows[0]).toEqual(["Beta Org", 1200, "1.02", "0.01"]);
	});
});

describe("ROIReports read recovery", () => {
	it("shows retry affordances instead of empty claims when section reads fail with no cache", async () => {
		const workflowRefetch = vi.fn();
		const orgRefetch = vi.fn();
		const trendRefetch = vi.fn();

		mockUseROIByWorkflow.mockReturnValue({
			data: undefined,
			isLoading: false,
			error: new Error("workflow read failed"),
			isFetching: false,
			refetch: workflowRefetch,
		});
		mockUseROIByOrganization.mockReturnValue({
			data: undefined,
			isLoading: false,
			error: new Error("organization read failed"),
			isFetching: false,
			refetch: orgRefetch,
		});
		mockUseROITrends.mockReturnValue({
			data: undefined,
			isLoading: false,
			error: new Error("trend read failed"),
			isFetching: false,
			refetch: trendRefetch,
		});

		await renderPage();

		expect(
			screen.getByText(
				/Could not update the workflow breakdown, organization breakdown, trend chart\./,
			),
		).toBeVisible();
		expect(screen.getByText("Couldn't load workflow ROI.")).toBeVisible();
		expect(
			screen.getByText("Couldn't load organization ROI."),
		).toBeVisible();
		expect(screen.getByText("Couldn't load ROI trend data.")).toBeVisible();
		expect(
			screen.queryByText("No workflow data available for this period"),
		).not.toBeInTheDocument();
		expect(
			screen.queryByText(
				"No organization data available for this period",
			),
		).not.toBeInTheDocument();
		expect(
			screen.queryByText("No trend data available for this period"),
		).not.toBeInTheDocument();

		const workflowAlert = screen
			.getByText("Couldn't load workflow ROI.")
			.closest<HTMLElement>('[role="alert"]');
		expect(workflowAlert).toBeTruthy();
		await within(workflowAlert!)
			.getByRole("button", {
				name: "Retry loading",
			})
			.click();
		expect(workflowRefetch).toHaveBeenCalledTimes(1);
	});

	it("labels hours saved as hours", async () => {
		await renderPage();

		expect(screen.getByText("6.0 hrs")).toBeVisible();
		expect(screen.getByText("Saved by automation")).toBeVisible();
	});

	it("retains cached workflow rows and exposes retry while the read is failing", async () => {
		const workflowRefetch = vi.fn();

		mockUseROIByWorkflow.mockReturnValue({
			data: makeWorkflow(),
			isLoading: false,
			error: new Error("workflow read failed"),
			isFetching: false,
			refetch: workflowRefetch,
		});

		await renderPage();

		expect(
			within(
				screen.getByRole("region", { name: "workflow ROI" }),
			).getByText("Ticket Sync"),
		).toBeVisible();
		expect(
			screen.getByText(/Previously loaded records are shown below\./),
		).toBeVisible();
		expect(
			screen.queryByText("No workflow data available for this period"),
		).not.toBeInTheDocument();
		const workflowAlert = screen
			.getByText(/Couldn't load workflow ROI\./)
			.closest<HTMLElement>('[role="alert"]');
		expect(workflowAlert).toBeTruthy();
		await within(workflowAlert!)
			.getByRole("button", {
				name: "Retry loading",
			})
			.click();
		expect(workflowRefetch).toHaveBeenCalledTimes(1);
	});
});

 it("shows a scoped report reader known scopes without Global or organization discovery", () => {
    mockUseAuthorization.mockReturnValue({
        authorization: { home_organization_id: "contoso" },
        canAnywhere: (permission: string) => permission === "reports.read",
        canAt: (_permission: string, target: { id?: string }) => target.id === "contoso",
    });
    renderWithProviders(<ROIReports />);
    expect(screen.getByRole("heading", { name: "ROI Reports" })).toBeVisible();
    expect(mockUseOrganizations).toHaveBeenLastCalledWith({ enabled: false });
    const scope = mockOrganizationScope.mock.lastCall?.[0];
    expect(scope.showGlobal).toBe(false);
    expect(scope.loadOrganizations).toBe(false);
    expect(scope.knownOrganizations).toContainEqual({ id: "contoso", name: "Home organization" });
    expect(scope.filterOrganizations({ id: "contoso" })).toBe(true);
    expect(scope.filterOrganizations({ id: "fabrikam" })).toBe(false);
 });
