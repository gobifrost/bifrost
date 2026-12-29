/**
 * Tests for the polished Solution detail view — breadcrumb, tab counts, the
 * required-config warning banner, entity links carrying `?from=solution:`, and
 * the Configs tab as the config-value entry surface.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import {
	fireEvent,
	renderWithProviders,
	screen,
	waitFor,
	within,
} from "@/test-utils";
import { act } from "@testing-library/react";
import { useContext } from "react";
import { SolutionDetail } from "./SolutionDetail";
import { UNSAFE_NavigationContext, useLocation } from "react-router-dom";

const APP_LOGO_DATA_URL =
	"data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciLz4=";

const wsMocks = vi.hoisted(() => ({
	platformJobCallback: undefined as
		((job: Record<string, unknown>) => void) | undefined,
	jobSpecificCallback: undefined as
		((job: Record<string, unknown>) => void) | undefined,
}));

vi.mock("@/services/websocket", () => ({
	webSocketService: {
		onAnyPlatformJobUpdate: vi.fn(
			(callback: (job: Record<string, unknown>) => void) => {
				wsMocks.platformJobCallback = callback;
				return vi.fn();
			},
		),
		onPlatformJobUpdate: vi.fn(
			(
				_jobId: string,
				callback: (job: Record<string, unknown>) => void,
			) => {
				wsMocks.jobSpecificCallback = callback;
				return vi.fn();
			},
		),
	},
}));

let mobileAccess = false;
vi.mock("@/hooks/useMediaQuery", () => ({
	useMediaQuery: () => mobileAccess,
}));

const mockNavigate = vi.fn();
vi.mock("react-router-dom", async () => {
	const actual =
		await vi.importActual<typeof import("react-router-dom")>(
			"react-router-dom",
		);
	return {
		...actual,
		useNavigate: () => mockNavigate,
		useParams: () => ({ solutionId: "sol-1" }),
	};
});

vi.mock("sonner", () => ({
	toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("@/hooks/useOrganizations", () => ({
	useOrganizations: () => ({
		data: [{ id: "org-1", name: "Acme Corp" }],
	}),
}));

vi.mock("@/contexts/AuthContext", () => ({
	useAuth: () => ({ isPlatformAdmin: true }),
}));

const mockFilesExplorer = vi.fn();
vi.mock("@/components/files/FilesExplorer", () => ({
	FilesExplorer: (props: { install?: string; installName?: string }) => {
		mockFilesExplorer(props);
		return (
			<div data-testid="solution-files-explorer">
				Files Explorer {props.install} {props.installName}
			</div>
		);
	},
}));

vi.mock("@/components/forms/FormShareDialog", () => ({
	FormShareDialog: ({ formName }: { formName: string }) => (
		<div role="dialog">Share {formName}</div>
	),
}));

const mockGetSolutionEntities = vi.fn();
const mockGetSolutionSetup = vi.fn();
const mockUpdateSolution = vi.fn();
const mockDeleteSolution = vi.fn();
const mockUninstallSolution = vi.fn();
const mockGetSolutionDeletionSummary = vi.fn();
const mockSetSolutionConfig = vi.fn();
const mockExportSolution = vi.fn();
const mockCreateSolutionExportJob = vi.fn();
const mockListSolutionExportJobs = vi.fn();
const mockDownloadSolutionExportJob = vi.fn();
const mockGetSolutionCaptureCandidates = vi.fn();
const mockCaptureSolutionEntities = vi.fn();
const mockSyncSolution = vi.fn();
const mockDisconnectSolutionGit = vi.fn();
const mockPreviewSolutionFromRepo = vi.fn();
const mockGetSolutionReadme = vi.fn();
const mockGetSolutionSdkStatus = vi.fn();
const mockUpdateSolutionAppSdks = vi.fn();
const mockCreateWorkflowKey = vi.fn();
const mockRevokeWorkflowKey = vi.fn();
vi.mock("@/services/solutions", async (importOriginal) => ({
	SolutionPermissionError: (await importOriginal<typeof import("@/services/solutions")>()).SolutionPermissionError,
	getSolutionEntities: (...a: unknown[]) => mockGetSolutionEntities(...a),
	getSolutionSetup: (...a: unknown[]) => mockGetSolutionSetup(...a),
	getSolutionReadme: (...a: unknown[]) => mockGetSolutionReadme(...a),
	getSolutionSdkStatus: (...a: unknown[]) => mockGetSolutionSdkStatus(...a),
	updateSolutionAppSdks: (...a: unknown[]) => mockUpdateSolutionAppSdks(...a),
	updateSolution: (...a: unknown[]) => mockUpdateSolution(...a),
	deleteSolution: (...a: unknown[]) => mockDeleteSolution(...a),
	uninstallSolution: (...a: unknown[]) => mockUninstallSolution(...a),
	getSolutionDeletionSummary: (...a: unknown[]) =>
		mockGetSolutionDeletionSummary(...a),
	setSolutionConfig: (...a: unknown[]) => mockSetSolutionConfig(...a),
	exportSolution: (...a: unknown[]) => mockExportSolution(...a),
	createSolutionExportJob: (...a: unknown[]) =>
		mockCreateSolutionExportJob(...a),
	listSolutionExportJobs: (...a: unknown[]) =>
		mockListSolutionExportJobs(...a),
	downloadSolutionExportJob: (...a: unknown[]) =>
		mockDownloadSolutionExportJob(...a),
	syncSolution: (...a: unknown[]) => mockSyncSolution(...a),
	previewSolutionFromRepo: (...a: unknown[]) =>
		mockPreviewSolutionFromRepo(...a),
	disconnectSolutionGit: (...a: unknown[]) => mockDisconnectSolutionGit(...a),
	getSolutionCaptureCandidates: (...a: unknown[]) =>
		mockGetSolutionCaptureCandidates(...a),
	captureSolutionEntities: (...a: unknown[]) =>
		mockCaptureSolutionEntities(...a),
}));

const mockObservePlatformJob = vi.fn();
vi.mock("@/services/platformJobs", () => ({
	observePlatformJob: (...args: unknown[]) => mockObservePlatformJob(...args),
}));

vi.mock("@/services/workflowKeys", () => ({
	workflowKeysService: {
		createWorkflowKey: (...a: unknown[]) => mockCreateWorkflowKey(...a),
		revokeWorkflowKey: (...a: unknown[]) => mockRevokeWorkflowKey(...a),
	},
}));

function makeEntities(statusOverride = "active") {
	return {
		solution: {
			id: "sol-1",
			slug: "my-solution",
			name: "My Solution",
			organization_id: "org-1",
			global_repo_access: false,
			git_connected: false,
			git_repo_url: null,
			scope: "org",
			status: statusOverride,
			setup_complete: true,
		},
		workflows: [
			{
				id: "wf-1",
				name: "Sync Tickets",
				description: "Sync external tickets",
				type: "workflow",
				category: "Support",
				path: "workflows/tickets.py",
				function_name: "sync_tickets",
			},
		],
		apps: [
			{
				id: "app-1",
				name: "Solution App",
				slug: "solution-app",
				description: "Solution app",
				app_model: "standalone_v2",
				is_published: true,
				has_unpublished_changes: false,
				logo_url: APP_LOGO_DATA_URL,
			},
		],
		forms: [
			{
				id: "form-1",
				name: "Ticket Intake",
				description: "Collect ticket context",
				is_active: true,
				organization_id: "org-1",
			},
		],
		agents: [],
		tables: [{ id: "tbl-1", name: "Customers" }],
		claims: [
			{
				id: "claim-1",
				name: "customer_regions",
				description: "Regions for the current user",
				type: "list",
				source_table: "customers",
				select: "region",
			},
		],
		configs: [
			{
				id: "cfg-1",
				key: "api_token",
				type: "secret",
				required: true,
				description: "Upstream API token",
				value_set: false,
			},
			{
				id: "cfg-2",
				key: "base_url",
				type: "string",
				required: false,
				description: null,
				value_set: true,
			},
		],
		required_configs_unset: ["api_token"],
	};
}

async function renderPage() {
	return renderWithProviders(<SolutionDetail />);
}

beforeEach(() => {
	mobileAccess = false;
	vi.clearAllMocks();
	mockGetSolutionEntities.mockResolvedValue(makeEntities());
	mockGetSolutionSetup.mockResolvedValue({ setup_complete: true, items: [] });
	mockGetSolutionReadme.mockResolvedValue({ readme: null });
	mockGetSolutionSdkStatus.mockResolvedValue({
		solution_id: "sol-1",
		sdk_status: "current",
		actionable_count: 0,
		apps: [],
	});
	mockUpdateSolutionAppSdks.mockResolvedValue({
		solution_id: "sol-1",
		accepted: [],
		skipped: [],
	});
	mockPreviewSolutionFromRepo.mockResolvedValue({ diff: {} });
	mockObservePlatformJob.mockReturnValue({
		promise: Promise.resolve(undefined),
		cancel: vi.fn(),
	});
	mockListSolutionExportJobs.mockResolvedValue({ jobs: [] });
	mockCreateSolutionExportJob.mockResolvedValue({
		id: "job-1",
		solution_id: "sol-1",
		status: "pending",
		progress_percent: 0,
		created_at: "2026-06-25T12:00:00Z",
		updated_at: "2026-06-25T12:00:00Z",
	});
	mockDownloadSolutionExportJob.mockResolvedValue(undefined);
	mockGetSolutionDeletionSummary.mockResolvedValue({
		solution_id: "sol-1",
		files: 2,
		tables: 1,
		workflows: 3,
		apps: 0,
		forms: 1,
		agents: 0,
		claims: 1,
		config_declarations: 2,
		events: 0,
		external_event_subscriptions: 0,
	});
	mockGetSolutionCaptureCandidates.mockResolvedValue({
		workflows: [],
		apps: [],
		forms: [],
		agents: [],
		tables: [{ id: "tbl-2", name: "Orders", description: "Order data" }],
		claims: [],
		configs: [],
	});
	mockCaptureSolutionEntities.mockResolvedValue({
		solution_id: "sol-1",
		workflows_captured: 0,
		apps_captured: 0,
		forms_captured: 0,
		agents_captured: 0,
		tables_captured: 1,
		claims_captured: 0,
		config_declarations_captured: 0,
	});
});

it("opens a bookmarked Exports tab and keeps tab navigation in the URL", async () => {
	function Location() {
		return (
			<output aria-label="Current tab URL">{useLocation().search}</output>
		);
	}
	const { user } = renderWithProviders(
		<>
			<SolutionDetail />
			<Location />
		</>,
		{ initialEntries: ["/solutions/sol-1?tab=exports&from=docs"] },
	);
	const exports = await screen.findByRole("tab", { name: "Exports" });
	expect(exports).toHaveAttribute("aria-selected", "true");
	expect(
		await screen.findByText("No backup exports queued yet."),
	).toBeInTheDocument();
	await user.click(screen.getByRole("tab", { name: /^Overview/ }));
	expect(
		screen.getByRole("status", { name: "Current tab URL" }),
	).toHaveTextContent("tab=overview");
	expect(
		screen.getByRole("status", { name: "Current tab URL" }),
	).toHaveTextContent("from=docs");
});

it("adds one history entry per tab selection so Back returns to the bookmarked tab", async () => {
	function HistoryControls() {
		const { navigator } = useContext(UNSAFE_NavigationContext);
		return <button onClick={() => navigator.go(-1)}>Browser Back</button>;
	}
	const { user } = renderWithProviders(
		<>
			<HistoryControls />
			<SolutionDetail />
		</>,
		{
			initialEntries: ["/solutions/sol-1?tab=exports"],
		},
	);
	await screen.findByText("No backup exports queued yet.");
	await user.click(screen.getByRole("tab", { name: "Overview" }));
	await user.click(screen.getByRole("button", { name: "Browser Back" }));
	expect(screen.getByRole("tab", { name: "Exports" })).toHaveAttribute(
		"aria-selected",
		"true",
	);
});

it("keeps the bookmarked tab while focusing another tab and changes it on activation", async () => {
	const { user } = renderWithProviders(<SolutionDetail />, {
		initialEntries: ["/solutions/sol-1?tab=exports"],
	});
	await screen.findByText("No backup exports queued yet.");
	act(() => screen.getByRole("tab", { name: "Overview" }).focus());
	expect(screen.getByRole("tab", { name: "Exports" })).toHaveAttribute(
		"aria-selected",
		"true",
	);
	await user.keyboard("{Enter}");
	expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute(
		"aria-selected",
		"true",
	);
});

it("keeps Overview as the default for an unknown tab bookmark", async () => {
	renderWithProviders(<SolutionDetail />, {
		initialEntries: ["/solutions/sol-1?tab=unknown"],
	});
	expect(
		await screen.findByRole("tab", { name: /^Overview/ }),
	).toHaveAttribute("aria-selected", "true");
});

describe("SolutionDetail", () => {
	it("renders the breadcrumb link and install name", async () => {
		await renderPage();
		await screen.findByTestId("solution-detail");

		const crumb = screen.getByRole("link", { name: /solutions/i });
		expect(crumb).toHaveAttribute("href", "/solutions");
		expect(
			screen.getByRole("heading", { name: "My Solution" }),
		).toBeInTheDocument();
	});

	it("keeps the README read-only even for manual installs", async () => {
		await renderPage();
		await screen.findByTestId("solution-detail");

		expect(
			await screen.findByText(/no setup instructions provided/i),
		).toBeInTheDocument();
		expect(
			screen.queryByText(/add setup instructions/i),
		).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: /write readme/i }),
		).not.toBeInTheDocument();
	});

	it("renders the version and upgraded-from subtext", async () => {
		const entities = makeEntities();
		entities.solution = {
			...entities.solution,
			version: "2.1.0",
			upgraded_from_version: "2.0.0",
		} as typeof entities.solution;
		mockGetSolutionEntities.mockResolvedValue(entities);
		await renderPage();
		await screen.findByTestId("solution-detail");

		expect(screen.getByText("v2.1.0")).toBeInTheDocument();
		expect(screen.getByText(/upgraded from v2\.0\.0/i)).toBeInTheDocument();
	});

	it("renders the 3 top-level tabs with Contents total + Configuration count", async () => {
		await renderPage();
		await screen.findByTestId("solution-detail");

		expect(screen.getByTestId("tab-overview")).toHaveTextContent(
			"Overview",
		);

		// Contents collapses the 6 entity inventories; its count is the total
		// (1 workflow + 1 app + 1 form + 0 agents + 1 table + 1 claim = 5 in the
		// fixture).
		const contents = screen.getByTestId("tab-contents");
		expect(contents).toHaveTextContent("Contents");
		expect(contents).toHaveTextContent("5");

		const configuration = screen.getByTestId("tab-configuration");
		expect(configuration).toHaveTextContent("Configuration");
		expect(configuration).toHaveTextContent("2");

		expect(screen.getByTestId("tab-exports")).toHaveTextContent("Exports");
	});

	it("clears setup warnings from live setup status even when the persisted flag is stale", async () => {
		const entities = makeEntities();
		entities.solution = {
			...entities.solution,
			setup_complete: false,
		} as typeof entities.solution;
		mockGetSolutionEntities.mockResolvedValue(entities);
		mockGetSolutionSetup.mockResolvedValue({
			setup_complete: true,
			items: [
				{
					key: "wf-1",
					type: "workflow_endpoint_key",
					required: true,
					is_set: true,
					kind: "workflow_endpoint_key",
					has_oauth: false,
					connected: false,
					workflow_id: "wf-1",
					workflow_name: "Ticket Webhook",
					allowed_methods: ["POST"],
				},
			],
		});

		await renderPage();
		await screen.findByTestId("solution-detail");

		await waitFor(() =>
			expect(
				screen.queryByTestId("continue-setup"),
			).not.toBeInTheDocument(),
		);
		expect(
			screen.queryByTestId("incomplete-badge"),
		).not.toBeInTheDocument();
		expect(
			screen.queryByTestId("config-tab-warning"),
		).not.toBeInTheDocument();
	});

	it("returns to overview when completed setup is dismissed", async () => {
		mockGetSolutionSetup.mockResolvedValue({
			setup_complete: true,
			items: [
				{
					key: "wf-1",
					type: "workflow_endpoint_key",
					required: true,
					is_set: true,
					kind: "workflow_endpoint_key",
					has_oauth: false,
					connected: false,
					workflow_id: "wf-1",
					workflow_name: "Ticket Webhook",
					allowed_methods: ["POST"],
				},
			],
		});
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-configuration"));
		expect(
			await screen.findByText(/all required setup is complete/i),
		).toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: /done/i }));

		await waitFor(() =>
			expect(screen.getByTestId("tab-overview")).toHaveAttribute(
				"data-state",
				"active",
			),
		);
	});

	it("lists backup export jobs on the Exports tab and downloads completed jobs", async () => {
		mockListSolutionExportJobs.mockResolvedValue({
			jobs: [
				{
					id: "job-1",
					solution_id: "sol-1",
					status: "completed",
					progress_percent: 100,
					artifact_size_bytes: 2048,
					created_at: "2026-06-25T12:00:00Z",
					updated_at: "2026-06-25T12:05:00Z",
					completed_at: "2026-06-25T12:05:00Z",
					expires_at: "2026-07-02T12:05:00Z",
					download_url: "/api/solutions/export-jobs/job-1/download",
				},
			],
		});
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-exports"));

		expect(await screen.findByText("completed")).toBeInTheDocument();
		expect(screen.getByText(/2(?:\.0)? KB/)).toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: /download/i }));

		await waitFor(() =>
			expect(mockDownloadSolutionExportJob).toHaveBeenCalledWith("job-1"),
		);
	});

	it("shows an error state when backup export jobs fail to load", async () => {
		mockListSolutionExportJobs.mockRejectedValue(
			new Error("Failed to list backup exports"),
		);
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-exports"));

		expect(
			await screen.findByText("Couldn't load backup exports."),
		).toBeInTheDocument();
	});

	it("queues Backup exports instead of directly downloading", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("solution-actions"));
		await user.click(
			await screen.findByRole("menuitem", { name: /export/i }),
		);
		await user.click(screen.getByLabelText(/^backup/i));
		await user.type(screen.getByLabelText(/^password/i), "hunter2");
		await user.click(screen.getByRole("button", { name: /queue backup/i }));

		await waitFor(() =>
			expect(mockCreateSolutionExportJob).toHaveBeenCalledWith("sol-1", {
				password: "hunter2",
				options: {
					includeConfigs: true,
					includeSecrets: false,
					includeTables: false,
					includeFiles: true,
				},
			}),
		);
		expect(mockExportSolution).not.toHaveBeenCalled();
	});

	it("shows the per-type chips inside Contents", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-contents"));
		const tables = screen.getByTestId("chip-tables");
		expect(tables).toHaveTextContent("Tables");
		expect(tables).toHaveTextContent("1");
		const workflows = screen.getByTestId("chip-workflows");
		expect(workflows).toHaveTextContent("Workflows");
		expect(workflows).toHaveTextContent("1");
		expect(screen.getByTestId("chip-claims")).toHaveTextContent(
			"Custom Claims",
		);
	});

	it("opens the requested Contents filter from an Overview entity count", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByRole("button", { name: /1 workflows/i }));

		expect(screen.getByTestId("tab-contents")).toHaveAttribute(
			"data-state",
			"active",
		);
		expect(screen.getByTestId("chip-workflows")).toHaveTextContent(
			"Workflows",
		);
		expect(screen.getByText("Sync Tickets")).toBeInTheDocument();
		expect(
			screen.queryByTestId("summary-workflows"),
		).not.toBeInTheDocument();
	});

	it("opens Files directly from the Overview Files count", async () => {
		const entities = makeEntities();
		(entities as Record<string, unknown>).files = [
			{ location: "reports", path: "demo/readme.txt", size: 2 },
		];
		mockGetSolutionEntities.mockResolvedValue(entities);
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByRole("button", { name: /1 files/i }));

		expect(screen.getByTestId("tab-contents")).toHaveAttribute(
			"data-state",
			"active",
		);
		expect(
			await screen.findByTestId("solution-files-explorer"),
		).toHaveTextContent("Files Explorer sol-1 My Solution");
	});

	it("renders the update action and the overflow menu in the header", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		expect(
			screen.getByRole("button", { name: /update/i }),
		).toBeInTheDocument();

		// The secondary actions (Capture, Export, Edit, Delete) live behind the
		// "⋯" overflow menu now, not as a flat row of buttons.
		await user.click(screen.getByTestId("solution-actions"));
		expect(
			await screen.findByRole("menuitem", { name: /capture/i }),
		).toBeInTheDocument();
	});

	it("opens the scoped update dialog from the header", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByRole("button", { name: /update/i }));

		expect(
			await screen.findByRole("heading", { name: /update solution/i }),
		).toBeInTheDocument();
	});

	it("opens the capture picker from the header", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("solution-actions"));
		await user.click(
			await screen.findByRole("menuitem", { name: /capture/i }),
		);

		expect(
			await screen.findByRole("heading", {
				name: /capture existing entities/i,
			}),
		).toBeInTheDocument();
		expect(
			await screen.findByLabelText(/capture orders/i),
		).toBeInTheDocument();
	});

	it("shows the setup-incomplete banner", async () => {
		await renderPage();
		expect(
			await screen.findByTestId("required-config-warning"),
		).toBeInTheDocument();
		expect(
			screen.getByText(
				/setup incomplete .* 1 required config needs a value/i,
			),
		).toBeInTheDocument();
	});

	it("opens workflow execution from the shared card", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-contents"));
		await user.click(screen.getByTestId("chip-workflows"));
		expect(
			screen
				.getAllByRole("link", { name: "Sync Tickets" })
				.map((link) => link.getAttribute("href")),
		).toContain("/workflows/Sync%20Tickets/execute?from=solution:sol-1");
	});

	it("opens the shared form card without exposing edit controls", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-contents"));
		await user.click(screen.getByTestId("chip-forms"));
		expect(screen.getByText("Ticket Intake")).toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: /edit form/i }),
		).not.toBeInTheDocument();

		expect(
			screen
				.getAllByRole("link", { name: "Ticket Intake" })
				.map((link) => link.getAttribute("href")),
		).toContain("/execute/form-1?from=solution:sol-1");
	});

	it("opens sharing for a solution-managed form without exposing edit controls", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-contents"));
		await user.click(screen.getByTestId("chip-forms"));
		await user.click(
			screen.getByRole("button", { name: "Ticket Intake actions" }),
		);

		expect(
			screen.getByRole("menuitem", { name: "Share Form" }),
		).toBeInTheDocument();
		expect(
			screen.queryByRole("menuitem", { name: "Edit Form" }),
		).not.toBeInTheDocument();

		await user.click(screen.getByRole("menuitem", { name: "Share Form" }));
		expect(screen.getByRole("dialog")).toHaveTextContent(
			"Share Ticket Intake",
		);
	});

	it("uses the applications list open behavior for solution apps", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-contents"));
		await user.click(screen.getByTestId("chip-apps"));
		expect(screen.queryByText(/open published/i)).not.toBeInTheDocument();
		expect(screen.getByTestId("entity-logo")).toHaveAttribute(
			"src",
			APP_LOGO_DATA_URL,
		);
		expect(
			screen
				.getAllByRole("link", { name: "Solution App" })
				.map((link) => link.getAttribute("href")),
		).toContain("/apps/solution-app?from=solution:sol-1");
	});

	it("navigates a table row to its entity page with ?from=solution:", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-contents"));
		await user.click(screen.getByTestId("chip-tables"));
		// Entity surfaces render the shared DataTable (Roles paradigm): rows are
		// clickable and navigate, carrying the from=solution backlink.
		await user.click(screen.getByRole("row", { name: /customers/i }));
		expect(mockNavigate).toHaveBeenCalledWith(
			"/tables/tbl-1?from=solution:sol-1",
		);
	});

	it("opens entity table row hrefs on ctrl-click with ?from=solution:", async () => {
		const open = vi.spyOn(window, "open").mockImplementation(() => null);
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-contents"));
		await user.click(screen.getByTestId("chip-tables"));
		const row = screen.getByRole("row", { name: /customers/i });
		fireEvent.click(within(row).getAllByText("-")[0], {
			ctrlKey: true,
		});

		expect(open).toHaveBeenCalledWith(
			"/tables/tbl-1?from=solution:sol-1",
			"_blank",
		);
	});

	it("filters entity rows with the tab's search box", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-contents"));
		await user.click(screen.getByTestId("chip-tables"));
		expect(
			screen.getByRole("row", { name: /customers/i }),
		).toBeInTheDocument();

		await user.type(screen.getByPlaceholderText("Search tables..."), "zzz");
		// SearchBox debounces input before propagating it.
		expect(await screen.findByText(/no tables match/i)).toBeInTheDocument();
		expect(
			screen.queryByRole("row", { name: /customers/i }),
		).not.toBeInTheDocument();
	});

	it("shows Set/Not set status and config inputs on the Configuration tab", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-configuration"));

		expect(screen.getByTestId("config-status-api_token")).toHaveTextContent(
			"Not set",
		);
		expect(screen.getByTestId("config-status-base_url")).toHaveTextContent(
			"Set",
		);
		expect(
			screen.getByTestId("config-value-input-api_token"),
		).toBeInTheDocument();
		expect(screen.getByTestId("save-config-api_token")).toBeInTheDocument();
	});

	it("saves a config value with the right key, value, type, and org", async () => {
		mockSetSolutionConfig.mockResolvedValue(undefined);
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-configuration"));
		await user.type(
			screen.getByTestId("config-value-input-api_token"),
			"sekret",
		);
		await user.click(screen.getByTestId("save-config-api_token"));

		expect(mockSetSolutionConfig).toHaveBeenCalledWith({
			key: "api_token",
			value: "sekret",
			type: "secret",
			organizationId: "org-1",
		});
	});

	it("shows the zip 'Update' action when not git-connected", async () => {
		await renderPage();
		await screen.findByTestId("solution-detail");

		expect(screen.getByTestId("update-solution")).toBeInTheDocument();
		expect(
			screen.getByRole("button", { name: "Connect Git" }),
		).toBeInTheDocument();
		expect(screen.queryByTestId("update-now")).not.toBeInTheDocument();
		expect(
			screen.queryByTestId("update-available-badge"),
		).not.toBeInTheDocument();
	});

	it("previews the stable release when a Solution follows releases", async () => {
		const entities = makeEntities();
		Object.assign(entities.solution, {
			git_connected: true,
			git_tracking: "latest_release",
			git_auto_deploy: "hourly",
			git_repo_url: "https://github.com/acme/sol",
			git_ref: null,
		});
		mockGetSolutionEntities.mockResolvedValue(entities);
		const { user } = await renderPage();
		await user.click(
			await screen.findByRole("button", {
				name: "Update from Latest Stable Release",
			}),
		);
		await waitFor(() =>
			expect(mockPreviewSolutionFromRepo).toHaveBeenCalledWith(
				expect.objectContaining({ git_tracking: "latest_release" }),
			),
		);
		expect(screen.getByText(/Auto-Deploy Hourly/)).toBeInTheDocument();
	});

	it("offers Update from the configured ref and Disconnect Git for a connected install", async () => {
		const entities = makeEntities();
		entities.solution = {
			...entities.solution,
			git_connected: true,
			git_repo_url: "https://github.com/acme/sol",
			git_ref: "main",
		} as unknown as typeof entities.solution;
		mockGetSolutionEntities.mockResolvedValue(entities);

		await renderPage();
		await screen.findByTestId("solution-detail");

		expect(
			screen.getByRole("button", { name: "Update from main" }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("button", { name: "Disconnect Git" }),
		).toBeInTheDocument();
		expect(screen.getByTestId("git-provenance")).toHaveTextContent(
			"https://github.com/acme/sol @ main",
		);
	});

	it("confirms disconnect before making the solution manually writable", async () => {
		mockDisconnectSolutionGit.mockResolvedValue({ id: "sol-1" });
		const entities = makeEntities();
		entities.solution = {
			...entities.solution,
			git_connected: true,
			git_repo_url: "https://github.com/acme/sol",
			git_ref: "main",
		} as unknown as typeof entities.solution;
		mockGetSolutionEntities.mockResolvedValue(entities);

		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");
		await user.click(
			screen.getByRole("button", { name: "Disconnect Git" }),
		);

		expect(
			await screen.findByRole("heading", { name: "Disconnect Git?" }),
		).toBeInTheDocument();
		expect(mockDisconnectSolutionGit).not.toHaveBeenCalled();
		await user.click(
			screen.getByRole("button", { name: "Disconnect Git" }),
		);
		await waitFor(() =>
			expect(mockDisconnectSolutionGit).toHaveBeenCalledWith("sol-1"),
		);
	});

	it("surfaces 'Update now' + an Update-available badge for a git-connected install with an available update", async () => {
		const entities = makeEntities();
		entities.solution = {
			...entities.solution,
			git_connected: true,
			git_repo_url: "https://github.com/acme/sol",
			version: "1.0.0",
			update_available_version: "1.1.0",
		} as unknown as typeof entities.solution;
		mockGetSolutionEntities.mockResolvedValue(entities);

		await renderPage();
		await screen.findByTestId("solution-detail");

		expect(screen.getByTestId("update-available-badge")).toHaveTextContent(
			"v1.1.0",
		);
		// The git-connected pull action replaces the zip re-upload action.
		expect(screen.getByTestId("update-now")).toBeInTheDocument();
		expect(screen.queryByTestId("update-solution")).not.toBeInTheDocument();
	});

	it("'Update now' confirms then calls syncSolution and invalidates", async () => {
		mockSyncSolution.mockResolvedValue(undefined);
		const entities = makeEntities();
		entities.solution = {
			...entities.solution,
			git_connected: true,
			git_repo_url: "https://github.com/acme/sol",
			version: "1.0.0",
			update_available_version: "1.1.0",
		} as unknown as typeof entities.solution;
		mockGetSolutionEntities.mockResolvedValue(entities);

		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("update-now"));
		// Confirm dialog before the destructive pull/replace.
		await screen.findByTestId("update-now-dialog");
		await user.click(screen.getByTestId("confirm-update-now"));

		await waitFor(() =>
			expect(mockSyncSolution).toHaveBeenCalledWith("sol-1"),
		);
		// On success the entities query refetches (clears the badge once the
		// backend drops update_available_version).
		await waitFor(() =>
			expect(mockGetSolutionEntities.mock.calls.length).toBeGreaterThan(
				1,
			),
		);
	});

	it("refreshes the Solution after a queued Git sync reaches a terminal success", async () => {
		mockSyncSolution.mockResolvedValue({ job_id: "solution-sync-job" });
		const entities = makeEntities();
		entities.solution = {
			...entities.solution,
			git_connected: true,
			git_repo_url: "https://github.com/acme/sol",
			git_ref: "main",
		} as unknown as typeof entities.solution;
		mockGetSolutionEntities.mockResolvedValue(entities);

		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");
		await user.click(screen.getByTestId("update-now"));
		await user.click(screen.getByTestId("confirm-update-now"));

		await waitFor(() =>
			expect(mockObservePlatformJob).toHaveBeenCalledWith(
				"solution-sync-job",
				expect.any(Function),
			),
		);
		const entityReadsBeforeTerminal =
			mockGetSolutionEntities.mock.calls.length;

		act(() => wsMocks.jobSpecificCallback?.({ status: "running" }));
		expect(mockGetSolutionEntities).toHaveBeenCalledTimes(
			entityReadsBeforeTerminal,
		);

		act(() => wsMocks.jobSpecificCallback?.({ status: "succeeded" }));
		await waitFor(() =>
			expect(mockGetSolutionEntities.mock.calls.length).toBeGreaterThan(
				entityReadsBeforeTerminal,
			),
		);
	});

	it("refreshes the Solution after a queued Git sync fails terminally", async () => {
		mockSyncSolution.mockResolvedValue({ job_id: "failed-sync-job" });
		const entities = makeEntities();
		entities.solution = {
			...entities.solution,
			git_connected: true,
			git_repo_url: "https://github.com/acme/sol",
			git_ref: "main",
		} as unknown as typeof entities.solution;
		mockGetSolutionEntities.mockResolvedValue(entities);

		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");
		await user.click(screen.getByTestId("update-now"));
		await user.click(screen.getByTestId("confirm-update-now"));
		const entityReadsBeforeTerminal =
			mockGetSolutionEntities.mock.calls.length;

		act(() => wsMocks.jobSpecificCallback?.({ status: "failed" }));
		await waitFor(() =>
			expect(mockGetSolutionEntities.mock.calls.length).toBeGreaterThan(
				entityReadsBeforeTerminal,
			),
		);
	});

	it("keeps Solution app SDK update action busy until durable jobs reach terminal state", async () => {
		mockGetSolutionSdkStatus.mockResolvedValue({
			solution_id: "sol-1",
			sdk_status: "update_available",
			actionable_count: 1,
			apps: [
				{
					application_id: "app-1",
					slug: "dispatch-board",
					sdk_status: "update_available",
					sdk_source_available: true,
					actionable: true,
				},
			],
		});
		mockUpdateSolutionAppSdks.mockResolvedValue({
			solution_id: "sol-1",
			accepted: [
				{
					application_id: "app-1",
					job_id: "job-1",
					status: "queued",
					reused: false,
					notification_id: null,
				},
			],
			skipped: [],
		});
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("solution-actions"));
		await user.click(screen.getByTestId("update-solution-app-sdks"));
		await user.click(screen.getByTestId("solution-actions"));
		expect(
			screen.getByTestId("update-solution-app-sdks"),
		).toHaveTextContent("Updating app SDKs");
		expect(screen.getByTestId("update-solution-app-sdks")).toHaveAttribute(
			"aria-disabled",
			"true",
		);

		act(() => {
			wsMocks.platformJobCallback?.({
				id: "job-1",
				job_type: "application.sdk_update",
				resource_type: "application",
				resource_id: "app-1",
				status: "running",
				title: "Update app SDK",
			});
		});
		expect(
			screen.getByTestId("update-solution-app-sdks"),
		).toHaveTextContent("Updating app SDKs");

		act(() => {
			wsMocks.platformJobCallback?.({
				id: "job-1",
				job_type: "application.sdk_update",
				resource_type: "application",
				resource_id: "app-1",
				status: "succeeded",
				title: "Update app SDK",
			});
		});

		await waitFor(() =>
			expect(
				screen.getByTestId("update-solution-app-sdks"),
			).toHaveTextContent("Update app SDKs"),
		);
		expect(
			screen.getByTestId("update-solution-app-sdks"),
		).not.toHaveAttribute("aria-disabled", "true");
	});

	it("renders a Files chip in Contents when the install has files", async () => {
		const entities = makeEntities();
		(entities as Record<string, unknown>).files = [
			{ location: "solutions", path: "data/hello.txt", size: 2 },
		];
		mockGetSolutionEntities.mockResolvedValue(entities);
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-contents"));
		const filesChip = screen.getByTestId("chip-files");
		expect(filesChip).toHaveTextContent("Files");
		expect(filesChip).toHaveTextContent("1");
	});

	it("embeds the solution-scoped file explorer from the Files chip", async () => {
		const entities = makeEntities();
		(entities as Record<string, unknown>).files = [
			{ location: "solutions", path: "data/hello.txt", size: 2 },
		];
		mockGetSolutionEntities.mockResolvedValue(entities);
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("tab-contents"));
		await user.click(screen.getByTestId("chip-files"));

		expect(
			await screen.findByTestId("solution-files-explorer"),
		).toHaveTextContent("Files Explorer sol-1 My Solution");
		expect(mockFilesExplorer).toHaveBeenCalledWith({
			install: "sol-1",
			installName: "My Solution",
			embedded: true,
		});
		const contentType = screen.getByRole("combobox", { name: "Content Type" });
		await user.click(contentType);
		await user.click(screen.getByRole("option", { name: /^All \(/ }));
		expect(
			screen.queryByTestId("solution-files-explorer"),
		).not.toBeInTheDocument();
		await user.click(contentType);
		await user.click(screen.getByRole("option", { name: "Files (1)" }));
		expect(
			await screen.findByTestId("solution-files-explorer"),
		).toBeInTheDocument();
		expect(screen.getByTestId("chip-files")).toHaveAttribute(
			"aria-pressed",
			"true",
		);
	});

	it("shows 'Uninstall' in the overflow menu for an active solution", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("solution-actions"));
		expect(
			await screen.findByTestId("uninstall-solution"),
		).toBeInTheDocument();
		expect(screen.getByTestId("hard-delete-solution")).toBeInTheDocument();
	});

	it("calls uninstallSolution when Uninstall is clicked", async () => {
		mockUninstallSolution.mockResolvedValue({
			...makeEntities().solution,
			status: "inactive",
		});
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("solution-actions"));
		await user.click(await screen.findByTestId("uninstall-solution"));

		await waitFor(() =>
			expect(mockUninstallSolution).toHaveBeenCalledWith("sol-1"),
		);
	});

	it("shows Reactivate button and no Uninstall in overflow menu for an inactive solution", async () => {
		mockGetSolutionEntities.mockResolvedValue(makeEntities("inactive"));
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		// Reactivate replaces Update in the header.
		expect(screen.getByTestId("reactivate-solution")).toBeInTheDocument();
		expect(screen.queryByTestId("update-solution")).not.toBeInTheDocument();
		// Inactive badge shown.
		expect(screen.getByTestId("status-inactive-badge")).toBeInTheDocument();

		// Overflow menu has no Uninstall but still has Delete permanently.
		await user.click(screen.getByTestId("solution-actions"));
		expect(
			screen.queryByTestId("uninstall-solution"),
		).not.toBeInTheDocument();
		expect(screen.getByTestId("hard-delete-solution")).toBeInTheDocument();
	});

	it("opens the zip install dialog with explicit reactivate intent for an inactive solution", async () => {
		mockGetSolutionEntities.mockResolvedValue(makeEntities("inactive"));
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("reactivate-solution"));

		const dialog = await screen.findByTestId("solution-dialog");
		expect(
			within(dialog).getByText("Reactivate Solution"),
		).toBeInTheDocument();
		expect(
			within(dialog).getByText(
				"Choose the exported package for this inactive install. Confirming reactivates the existing install in place.",
			),
		).toBeInTheDocument();
		expect(within(dialog).queryByText("From a repository")).toBeNull();
	});

	it("opens the hard-delete modal, lists deletion summary, disables Confirm until slug typed", async () => {
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("solution-actions"));
		await user.click(await screen.findByTestId("hard-delete-solution"));

		const modal = await screen.findByTestId("hard-delete-dialog");
		expect(modal).toBeInTheDocument();

		// Deletion summary is shown (mocked with 2 files, 1 table, etc.)
		const summaryList = await screen.findByTestId("deletion-summary-list");
		expect(summaryList).toHaveTextContent(/2 files/);
		expect(summaryList).toHaveTextContent(/1 table/);
		expect(summaryList).toHaveTextContent(/3 workflows/);
		expect(
			screen.queryByTestId("deletion-summary-external-listeners"),
		).toBeNull();

		expect(screen.getByTestId("hard-delete-slug")).toHaveTextContent(
			"my-solution",
		);
		expect(
			screen.getByText("Type the Solution slug to confirm"),
		).toBeInTheDocument();

		// Confirm is disabled until slug is typed.
		const confirmBtn = screen.getByTestId("confirm-hard-delete");
		expect(confirmBtn).toBeDisabled();

		const input = screen.getByTestId("hard-delete-confirm-input");
		await user.type(input, "wrong-slug");
		expect(confirmBtn).toBeDisabled();

		await user.clear(input);
		await user.type(input, "my-solution");
		expect(confirmBtn).not.toBeDisabled();
	});

	it("warns about external listeners the hard-delete will also remove", async () => {
		mockGetSolutionDeletionSummary.mockResolvedValue({
			solution_id: "sol-1",
			files: 0,
			tables: 0,
			workflows: 1,
			apps: 0,
			forms: 0,
			agents: 0,
			claims: 0,
			config_declarations: 0,
			events: 2,
			external_event_subscriptions: 3,
		});
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("solution-actions"));
		await user.click(await screen.findByTestId("hard-delete-solution"));

		const warning = await screen.findByTestId(
			"deletion-summary-external-listeners",
		);
		expect(warning).toHaveTextContent(
			/3 external listeners outside this Solution will also be removed/,
		);
	});

	it("calls deleteSolution with confirm=slug and navigates away on hard-delete", async () => {
		mockDeleteSolution.mockResolvedValue({
			solution_id: "sol-1",
			workflows_deleted: 3,
			apps_deleted: 0,
			forms_deleted: 1,
			agents_deleted: 0,
			claims_deleted: 1,
			config_declarations_deleted: 2,
			tables_deleted: 1,
			files_swept: 2,
		});
		const { user } = await renderPage();
		await screen.findByTestId("solution-detail");

		await user.click(screen.getByTestId("solution-actions"));
		await user.click(await screen.findByTestId("hard-delete-solution"));
		await screen.findByTestId("hard-delete-dialog");

		const input = screen.getByTestId("hard-delete-confirm-input");
		await user.type(input, "my-solution");
		await user.click(screen.getByTestId("confirm-hard-delete"));

		await waitFor(() =>
			expect(mockDeleteSolution).toHaveBeenCalledWith(
				"sol-1",
				"my-solution",
			),
		);
		await waitFor(() =>
			expect(mockNavigate).toHaveBeenCalledWith("/solutions"),
		);
	});
});

describe("Solution access layouts", () => {
	it.each([true, false])(
		"preserves keyboard access and search on mobile=%s",
		async (mobile) => {
			mobileAccess = mobile;
			const { user } = await renderPage();
			await screen.findByTestId("solution-detail");
			await user.click(screen.getByTestId("tab-access"));
			if (mobile) {
				expect(screen.queryByRole("table")).not.toBeInTheDocument();
				expect(
					screen.queryByRole("radio", { name: "Grid view" }),
				).not.toBeInTheDocument();
			} else {
				expect(screen.getByRole("table")).toBeInTheDocument();
				await user.click(
					screen.getByRole("radio", { name: "Grid view" }),
				);
				expect(screen.queryByRole("table")).not.toBeInTheDocument();
			}
			const record = screen.getByRole("button", { name: /Sync Tickets/ });
			record.focus();
			await user.keyboard("{Enter}");
			expect(await screen.findByRole("dialog")).toHaveAccessibleName(
				"Sync Tickets",
			);
			await user.keyboard("{Escape}");
			await waitFor(() => expect(record).toHaveFocus());
			await user.type(
				screen.getByPlaceholderText("Search access..."),
				"does not exist",
			);
			expect(
				await screen.findByText(/No access rows match/),
			).toBeInTheDocument();
		},
	);
});

it("retains failed configuration input and retries the scoped payload", async () => {
	let rejectSave!: (reason: Error) => void;
	mockSetSolutionConfig
		.mockImplementationOnce(
			() =>
				new Promise<void>((_resolve, reject) => {
					rejectSave = reject;
				}),
		)
		.mockResolvedValueOnce(undefined);
	const { user } = await renderPage();
	await screen.findByTestId("solution-detail");
	await user.click(screen.getByTestId("tab-configuration"));
	const input = screen.getByLabelText("api_token");
	await user.type(input, "synthetic-value{Enter}");
	expect(input).toBeDisabled();
	expect(screen.getByTestId("save-config-api_token")).toBeDisabled();
	rejectSave(new Error("Synthetic save failure"));
	expect(await screen.findByRole("alert")).toHaveTextContent(
		"Your entry is ready to retry",
	);
	expect(input).toHaveValue("synthetic-value");
	await user.click(screen.getByRole("button", { name: "Retry save" }));
	await waitFor(() => expect(input).toHaveValue(""));
	expect(mockSetSolutionConfig).toHaveBeenCalledTimes(2);
	expect(mockSetSolutionConfig.mock.calls[1]).toEqual(
		mockSetSolutionConfig.mock.calls[0],
	);
});

it("distinguishes setup loading and failure from an empty configuration", async () => {
	const entities = makeEntities();
	entities.configs = [];
	entities.required_configs_unset = [];
	mockGetSolutionEntities.mockResolvedValue(entities);
	let rejectSetup!: (reason: Error) => void;
	mockGetSolutionSetup
		.mockImplementationOnce(
			() =>
				new Promise((_resolve, reject) => {
					rejectSetup = reject;
				}),
		)
		.mockResolvedValueOnce({ setup_complete: true, items: [] });
	const { user } = await renderPage();
	await screen.findByTestId("solution-detail");
	await user.click(screen.getByTestId("tab-configuration"));
	expect(screen.getByRole("status")).toHaveTextContent(
		"Loading setup requirements",
	);
	expect(
		screen.queryByText("This Solution declares no configuration."),
	).not.toBeInTheDocument();
	rejectSetup(new Error("Synthetic setup failure"));
	expect(await screen.findByRole("alert")).toHaveTextContent(
		"Couldn't load setup requirements",
	);
	expect(
		screen.queryByText("This Solution declares no configuration."),
	).not.toBeInTheDocument();
	await user.click(
		screen.getByRole("button", { name: "Retry setup status" }),
	);
	expect(
		await screen.findByText("This Solution declares no configuration."),
	).toBeInTheDocument();
});

it("rechecks endpoint status after a rotation partially fails", async () => {
	let hasKey = true;
	mockGetSolutionSetup.mockImplementation(async () => ({
		setup_complete: hasKey,
		items: [
			{
				kind: "workflow_endpoint_key",
				key: "wf-1",
				workflow_id: "wf-1",
				workflow_name: "Sync Tickets",
				required: true,
				is_set: hasKey,
			},
		],
	}));
	mockRevokeWorkflowKey.mockImplementation(async () => {
		hasKey = false;
	});
	mockCreateWorkflowKey
		.mockRejectedValueOnce(new Error("Synthetic creation failure"))
		.mockResolvedValueOnce({ raw_key: "synthetic-test-key" });
	const { user } = await renderPage();
	await screen.findByTestId("solution-detail");
	await user.click(screen.getByTestId("tab-configuration"));
	await user.click(
		screen.getByRole("button", { name: "Rotate endpoint key" }),
	);
	expect(await screen.findByRole("alert")).toHaveTextContent(
		"Couldn't finish generating",
	);
	await user.click(
		screen.getByRole("button", { name: "Retry key generation" }),
	);
	await screen.findByRole("dialog");
	expect(mockRevokeWorkflowKey).toHaveBeenCalledTimes(1);
	expect(mockCreateWorkflowKey).toHaveBeenCalledTimes(2);
	expect(mockGetSolutionSetup.mock.calls.length).toBeGreaterThanOrEqual(3);
});

it("recovers export history loading without treating failure as empty", async () => {
	mockListSolutionExportJobs
		.mockRejectedValueOnce(new Error("Synthetic lookup failure"))
		.mockResolvedValueOnce({ jobs: [] });
	const { user } = await renderPage();
	await screen.findByTestId("solution-detail");
	await user.click(screen.getByTestId("tab-exports"));
	expect(await screen.findByRole("alert")).toHaveTextContent(
		"Couldn't load backup exports",
	);
	expect(
		screen.queryByText("No backup exports queued yet."),
	).not.toBeInTheDocument();
	await user.click(screen.getByRole("button", { name: "Retry exports" }));
	expect(
		await screen.findByText("No backup exports queued yet."),
	).toBeInTheDocument();
});

it("keeps failed export downloads available for retry", async () => {
	mockListSolutionExportJobs.mockResolvedValue({
		jobs: [
			{
				id: "retry-job",
				status: "completed",
				download_url: "/fixture",
				created_at: "2026-09-06T12:00:00Z",
			},
		],
	});
	mockDownloadSolutionExportJob
		.mockRejectedValueOnce(new Error("Synthetic download failure"))
		.mockResolvedValueOnce(undefined);
	const { user } = await renderPage();
	await screen.findByTestId("solution-detail");
	await user.click(screen.getByTestId("tab-exports"));
	await user.click(screen.getByRole("button", { name: "Download" }));
	expect(await screen.findByRole("alert")).toHaveTextContent(
		"Couldn't download this export",
	);
	await user.click(screen.getByRole("button", { name: "Retry download" }));
	await waitFor(() =>
		expect(screen.queryByRole("alert")).not.toBeInTheDocument(),
	);
	expect(mockDownloadSolutionExportJob.mock.calls).toEqual([
		["retry-job"],
		["retry-job"],
	]);
});

it("distinguishes failed README lookup from missing instructions and retries", async () => {
	mockGetSolutionReadme
		.mockRejectedValueOnce(new Error("Synthetic README failure"))
		// The shared editor supports level-two and level-three headings.
		.mockResolvedValueOnce({ readme: "## Recovered setup instructions" });
	const { user } = await renderPage();
	await screen.findByTestId("solution-detail");
	expect(await screen.findByRole("alert")).toHaveTextContent(
		"Couldn't load setup instructions",
	);
	expect(
		screen.queryByText("No setup instructions provided."),
	).not.toBeInTheDocument();
	await user.click(
		screen.getByRole("button", { name: "Retry instructions" }),
	);
	expect(
		await screen.findByRole("heading", {
			name: "Recovered setup instructions",
		}),
	).toBeInTheDocument();
});
