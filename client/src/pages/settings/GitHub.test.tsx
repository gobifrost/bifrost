import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import { useNotificationStore } from "@/stores/notificationStore";

import { renderWithProviders } from "@/test-utils";
import { GitHub } from "./GitHub";
import { toast } from "sonner";

vi.mock("@/contexts/AuthContext", () => ({
	useAuth: () => ({ user: { organizationId: null } }),
}));
const grant = vi.hoisted(() => ({
	workspace_bound: false,
	unavailable: [] as number[],
}));
vi.mock("./GitHubConnections", () => ({
	GitHubConnections: ({ children }: { children: React.ReactNode }) =>
		children,
	useGitHubConnections: () => ({
		data: {
			access: {
				source: {
					status: "verified",
					contents: "write",
				},
			},
			connections: [
				{
					id: "source",
					app_name: "Fixture App",
					workspace_bound: grant.workspace_bound,
					workspace_repository: "fixture-owner/app",
					enabled: true,
					can_write: true,
					auth_kind: "app",
					repositories: grant.unavailable.includes(10)
						? []
						: [
								{
									id: 10,
									full_name: "fixture-owner/app",
									default_branch: "main",
								},
							],
				},
			],
		},
		refetch: vi.fn(),
	}),
}));
vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock("./GitHubAppSetup", () => ({ GitHubAppSetup: () => null }));
vi.mock("@/services/githubGitApp", () => ({
	prepareWorkspaceConnection: vi.fn(async () => ({ setup_id: "app-setup" })),
}));
const {
	mockUseGitHubConfig,
	mockUseGitHubRepositories,
	mockPreviewConnect,
	mockEnqueueConnect,
	mockCreateRepoMutateAsync,
	mockDisconnectMutateAsync,
	mockValidateGitHubToken,
	mockListGitHubBranches,
} = vi.hoisted(() => ({
	mockUseGitHubConfig: vi.fn(),
	mockUseGitHubRepositories: vi.fn(),
	mockPreviewConnect: vi.fn(),
	mockEnqueueConnect: vi.fn(),
	mockCreateRepoMutateAsync: vi.fn(),
	mockDisconnectMutateAsync: vi.fn(),
	mockValidateGitHubToken: vi.fn(),
	mockListGitHubBranches: vi.fn(),
}));

vi.mock("@/hooks/useGitHub", () => ({
	useGitHubConfig: () => mockUseGitHubConfig(),
	useGitHubRepositories: (enabled?: boolean) =>
		mockUseGitHubRepositories(enabled),
	previewGitHubConnect: (...args: unknown[]) => mockPreviewConnect(...args),
	enqueueGitHubConnect: (...args: unknown[]) => mockEnqueueConnect(...args),
	useCreateGitHubRepository: () => ({
		mutateAsync: mockCreateRepoMutateAsync,
		isError: false,
		reset: vi.fn(),
	}),
	useDisconnectGitHub: () => ({
		mutateAsync: mockDisconnectMutateAsync,
		isError: false,
		reset: vi.fn(),
	}),
	validateGitHubToken: (...args: unknown[]) =>
		mockValidateGitHubToken(...args),
	listGitHubBranches: (...args: unknown[]) => mockListGitHubBranches(...args),
}));

beforeEach(() => {
	grant.workspace_bound = false;
	grant.unavailable = [];
	vi.clearAllMocks();
	useNotificationStore.getState().clearNotifications();
	Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
		value: vi.fn(),
		configurable: true,
	});
	mockUseGitHubConfig.mockReturnValue({
		data: {
			configured: false,
			token_saved: false,
			repo_url: null,
			branch: null,
			backup_path: null,
		},
		isLoading: false,
		isError: false,
		isFetching: false,
		refetch: vi.fn(),
	});
	mockUseGitHubRepositories.mockReturnValue({
		data: undefined,
		isError: false,
		isFetching: false,
		refetch: vi.fn(),
	});
	mockPreviewConnect.mockResolvedValue({
		token: "review-token",
		repository_url: "https://github.com/fixture-owner/app",
		branch: "preview",
		state: "requires_reconciliation",
		items: [
			{ path: "apps/local.tsx", classification: "local_only" },
			{ path: "apps/remote.tsx", classification: "remote_only" },
			{ path: "apps/same.tsx", classification: "identical" },
			{ path: "apps/shared.tsx", classification: "conflict" },
		],
	});
	mockEnqueueConnect.mockResolvedValue({
		job_id: "connect-job",
		status: "queued",
		notification_id: "notification-1",
	});
	mockCreateRepoMutateAsync.mockResolvedValue({
		full_name: "fixture-owner/new-repo",
		private: true,
	});
	mockDisconnectMutateAsync.mockResolvedValue({ success: true });
	mockValidateGitHubToken.mockResolvedValue({
		repositories: [
			{ full_name: "fixture-owner/app", private: true },
			{ full_name: "fixture-owner/site", private: false },
		],
		detected_repo: null,
	});
	mockListGitHubBranches.mockResolvedValue([
		{ name: "main", protected: true },
		{ name: "preview", protected: false },
	]);
});

describe("GitHub settings", () => {
	it("shows the binding fields before write access is available", () => {
		renderWithProviders(<GitHub />);
		expect(
			screen.getByRole("combobox", { name: "Connection" }),
		).toBeEnabled();
		expect(
			screen.getByRole("combobox", { name: "Repository" }),
		).toBeDisabled();
		expect(screen.getByRole("combobox", { name: "Branch" })).toBeDisabled();
		expect(
			screen.queryByRole("button", { name: "Set Up Workspace Sync" }),
		).toBeNull();
		expect(mockListGitHubBranches).not.toHaveBeenCalled();
	});
	it("shows GitHub's status and reason instead of calling a rate-limited token invalid", async () => {
		const detail =
			"GitHub token validation failed (HTTP 403): GitHub rate limit exceeded. Resets at: 1793126584";
		mockValidateGitHubToken.mockRejectedValueOnce(new Error(detail));
		const { user } = renderWithProviders(<GitHub />);
		await user.click(screen.getByRole("combobox", { name: "Connection" }));
		await user.click(
			await screen.findByRole("option", {
				name: /Personal Access Token/,
			}),
		);
		await user.type(
			screen.getByLabelText("GitHub Personal Access Token"),
			"synthetic-token",
		);
		await user.click(screen.getByRole("button", { name: "Validate" }));
		await waitFor(() =>
			expect(toast.error).toHaveBeenCalledWith(
				"Token Validation Failed",
				{ description: detail },
			),
		);
		expect(screen.getByRole("alert")).toHaveTextContent(detail);
		expect(screen.queryByText("Token validated.")).not.toBeInTheDocument();
		await user.type(
			screen.getByLabelText("GitHub Personal Access Token"),
			"-edited",
		);
		expect(screen.queryByRole("alert")).not.toBeInTheDocument();
	});

	it("refreshes Workspace Sync after an explicit reconciliation finishes", async () => {
		const configQuery = mockUseGitHubConfig();
		configQuery.refetch = vi
			.fn()
			.mockResolvedValue({ data: configQuery.data });
		const { user } = renderWithProviders(<GitHub />);

		await user.click(screen.getByRole("combobox", { name: "Connection" }));
		await user.click(
			await screen.findByRole("option", {
				name: /Personal Access Token/,
			}),
		);
		await user.type(
			screen.getByLabelText("GitHub Personal Access Token"),
			"ghp_fixture_token",
		);
		await user.click(screen.getByRole("button", { name: "Validate" }));

		await waitFor(() =>
			expect(mockValidateGitHubToken).toHaveBeenCalledWith(
				"ghp_fixture_token",
			),
		);
		expect(await screen.findByText("Token validated.")).toBeVisible();

		await user.click(screen.getByRole("combobox", { name: /repository/i }));
		await user.click(
			await screen.findByRole("option", { name: /fixture-owner\/app/i }),
		);
		await waitFor(() =>
			expect(mockListGitHubBranches).toHaveBeenCalledWith(
				"fixture-owner/app",
				undefined,
			),
		);

		await user.click(screen.getByRole("combobox", { name: /branch/i }));
		await user.click(
			await screen.findByRole("option", { name: /^preview$/i }),
		);
		await user.click(
			screen.getByRole("button", { name: "Review connection" }),
		);

		await waitFor(() =>
			expect(mockPreviewConnect).toHaveBeenCalledWith({
				repository_url: "fixture-owner/app",
				branch: "preview",
			}),
		);
		const review = await screen.findByRole("region", {
			name: "Review workspace connection",
		});
		expect(
			within(review).getByLabelText("Connection summary"),
		).toHaveTextContent("1 conflict");
		const reconcile = within(review).getByRole("radio", {
			name: /reconcile both/i,
		});
		await user.click(reconcile);
		expect(reconcile.closest("label")).toHaveClass(
			"has-[[data-state=checked]]:border-primary",
			"has-[[data-state=checked]]:bg-primary/5",
		);
		const keepLocal = within(review).getByRole("radio", {
			name: /keep local.*apps\/shared.tsx/i,
		});
		await user.click(keepLocal);
		expect(keepLocal.closest("label")).toHaveClass(
			"has-[[data-state=checked]]:border-primary",
			"has-[[data-state=checked]]:bg-primary/5",
		);
		await user.click(
			within(review).getByRole("button", { name: "Connect GitHub" }),
		);
		await waitFor(() =>
			expect(mockEnqueueConnect).toHaveBeenCalledWith({
				preview_token: "review-token",
				strategy: "reconcile",
				decisions: { "apps/shared.tsx": "local" },
				confirm_destructive: false,
			}),
		);

		await screen.findByText(/Connection queued/);
		expect(review).not.toBeInTheDocument();
		act(() => {
			useNotificationStore.getState().setNotification({
				id: "notification-1",
				category: "github_setup",
				title: "Connect",
				description: null,
				status: "completed",
				percent: 100,
				error: null,
				result: null,
				metadata: null,
				createdAt: "2026-12-14T00:00:00Z",
				updatedAt: "2026-12-14T00:00:01Z",
				userId: "admin",
			});
		});
		await waitFor(() => expect(configQuery.refetch).toHaveBeenCalledOnce());
	});

	it("requires an explicit connection and repository before preparing Workspace", async () => {
		const { user } = renderWithProviders(<GitHub />);
		const connection = screen.getByRole("combobox", { name: "Connection" });
		expect(connection).toHaveTextContent("Select a Connection");
		expect(
			screen.getByRole("combobox", { name: "Repository" }),
		).toBeDisabled();
		await user.click(connection);
		await user.click(screen.getByRole("option", { name: "Fixture App" }));
		await user.click(screen.getByRole("combobox", { name: "Repository" }));
		await user.click(
			screen.getByRole("option", { name: "fixture-owner/app" }),
		);
		await waitFor(() =>
			expect(mockListGitHubBranches).toHaveBeenCalledWith(
				"fixture-owner/app",
				"app-setup",
			),
		);

		expect(
			screen.getByRole("combobox", { name: "Repository" }),
		).toHaveTextContent("fixture-owner/app");
		expect(screen.getByRole("combobox", { name: "Branch" })).toBeVisible();
	});

	it("creates a repository with the current dialog draft and selects the created repo", async () => {
		const { user } = renderWithProviders(<GitHub />);

		await user.click(screen.getByRole("combobox", { name: "Connection" }));
		await user.click(
			await screen.findByRole("option", {
				name: /Personal Access Token/,
			}),
		);
		await user.type(
			screen.getByLabelText("GitHub Personal Access Token"),
			"ghp_token",
		);
		await user.click(screen.getByRole("button", { name: "Validate" }));
		await screen.findByText("Token validated.");

		await user.click(screen.getByRole("button", { name: "Create New" }));
		const dialog = screen.getByRole("dialog", {
			name: "Create New Repository",
		});
		await user.type(
			within(dialog).getByLabelText("Repository Name"),
			"new-repo",
		);
		await user.type(
			within(dialog).getByLabelText("Description (Optional)"),
			"Repository from settings",
		);
		await user.click(
			within(dialog).getByRole("button", { name: "Create Repository" }),
		);

		await waitFor(() =>
			expect(mockCreateRepoMutateAsync).toHaveBeenCalledWith({
				body: {
					name: "new-repo",
					description: "Repository from settings",
					private: true,
					organization: null,
				},
			}),
		);
		await waitFor(() =>
			expect(mockListGitHubBranches).toHaveBeenCalledWith(
				"fixture-owner/new-repo",
				undefined,
			),
		);
	});

	it("shows configured repository summary and disconnects through confirmation", async () => {
		mockUseGitHubConfig.mockReturnValue({
			data: {
				configured: true,
				token_saved: true,
				repo_url: "fixture-owner/configured",
				branch: "main",
				backup_path: null,
			},
			isLoading: false,
			isError: false,
			isFetching: false,
			refetch: vi.fn(),
		});
		const { user } = renderWithProviders(<GitHub />);

		expect(
			screen.queryByRole("combobox", { name: "Connection" }),
		).not.toBeInTheDocument();
		const summary = screen.getByRole("region", {
			name: "Connected GitHub repository",
		});
		expect(summary).toHaveTextContent("fixture-owner/configured");
		expect(summary).toHaveTextContent("main");

		await user.click(
			within(summary).getByRole("button", { name: "Disconnect" }),
		);
		const dialog = screen.getByRole("dialog", {
			name: "Disconnect Workspace Sync",
		});
		await user.click(
			within(dialog).getByRole("button", { name: "Disconnect" }),
		);

		await waitFor(() =>
			expect(mockDisconnectMutateAsync).toHaveBeenCalledWith({}),
		);
		expect(
			screen.getByRole("combobox", { name: "Connection" }),
		).toBeVisible();
		expect(
			screen.queryByLabelText("GitHub Personal Access Token"),
		).not.toBeInTheDocument();
	});
});

it.each([
	[10, "Configured GitHub repository"],
	[11, "Connected GitHub repository"],
] as const)(
	"checks only the bound repository when repository %i is lost",
	(id, label) => {
		grant.workspace_bound = true;
		grant.unavailable = [id];
		mockUseGitHubConfig.mockReturnValue({
			data: {
				configured: true,
				auth_kind: "app",
				repo_url: "https://github.com/fixture-owner/app",
				branch: "main",
			},
			refetch: vi.fn(),
		});
		renderWithProviders(<GitHub />);
		expect(screen.getByRole("region", { name: label })).toBeVisible();
	},
);
it("hides stale Workspace configuration after a failed refresh", () => {
	mockUseGitHubConfig.mockReturnValue({
		data: { configured: true, repo_url: "old/repository" },
		isError: true,
		refetch: vi.fn(),
	});
	renderWithProviders(<GitHub />);
	expect(screen.getByRole("alert")).toHaveTextContent(
		/Could not load GitHub configuration/,
	);
	expect(screen.queryByRole("button", { name: "Disconnect" })).toBeNull();
});

it("hides the entire GitHub page while a configuration refresh is in flight", () => {
	mockUseGitHubConfig.mockReturnValue({
		...mockUseGitHubConfig(),
		isFetching: true,
	});
	renderWithProviders(<GitHub />);
	expect(screen.getByText("Checking GitHub access…")).toBeVisible();
	expect(screen.queryByRole("heading", { name: "GitHub" })).toBeNull();
	expect(
		screen.queryByRole("heading", { name: "Workspace Sync" }),
	).toBeNull();
});
