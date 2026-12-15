import { beforeEach, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { GitHubAppSetup } from "./GitHubAppSetup";
import * as service from "@/services/githubGitApp";

vi.mock("@/services/githubGitApp", () => ({
	getGitAppSetup: vi.fn(),
	deleteGitAppSetup: vi.fn(),
	takeGitAppCallback: vi.fn(),
	completeGitAppCallback: vi.fn(),
	createGitApp: vi.fn(),
	configureExistingGitApp: vi.fn(),
	reuseSolutionGitApp: vi.fn(),
	submitGitAppManifest: vi.fn(),
	authorizeGitApp: vi.fn(),
	openGitAppAuthorization: vi.fn(),
	refreshGitAppInstallations: vi.fn(),
	listGitAppRepositories: vi.fn(),
	selectGitAppRepository: vi.fn(),
}));
const ready = {
	purpose: "workspace" as const,
	setup_id: "id",
	stage: "repository" as const,
	expires_at: "2030-01-01",
	app_name: "App",
	installations: [{ id: 10, account: "org" }],
	repositories: [],
};

beforeEach(() => {
	vi.resetAllMocks();
	Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
		value: vi.fn(),
		configurable: true,
	});
	vi.mocked(service.getGitAppSetup).mockResolvedValue(null);
	vi.mocked(service.takeGitAppCallback).mockReturnValue(null);
});

it("routes a Solution callback even when workspace Git is already connected", async () => {
	vi.mocked(service.takeGitAppCallback).mockReturnValue({
		code: "late",
		state: "manifest.state",
	});
	const callbackSetup = { ...ready, purpose: "solution" as const };
	vi.mocked(service.completeGitAppCallback).mockResolvedValue(callbackSetup);
	const onPurposeDetected = vi.fn();
	render(
		<GitHubAppSetup
			onPurposeDetected={onPurposeDetected}
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={true}
		/>,
	);
	await waitFor(() =>
		expect(service.takeGitAppCallback).toHaveBeenCalledOnce(),
	);
	expect(service.completeGitAppCallback).toHaveBeenCalledWith({
		code: "late",
		state: "manifest.state",
	});
	await waitFor(() =>
		expect(onPurposeDetected).toHaveBeenCalledWith(
			"solution",
			callbackSetup,
		),
	);
	expect(service.getGitAppSetup).not.toHaveBeenCalled();
});

it("creates an App with least permissions and explicit visibility", async () => {
	const user = userEvent.setup();
	render(
		<GitHubAppSetup
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	await user.type(await screen.findByLabelText("GitHub Owner"), "our-org");
	await user.click(
		screen.getByRole("button", { name: /^Create GitHub App$/ }),
	);
	await waitFor(() =>
		expect(service.createGitApp).toHaveBeenCalledWith({
			owner: "our-org",
			owner_type: "organization",
			name: "Bifrost Git Sync",
			public: false,
			workflows: false,
			allow_workspace_write: true,
			purpose: "workspace",
		}),
	);
});

it("only returns the verified selected repository to the existing Git UI", async () => {
	const user = userEvent.setup();
	const repository = {
		id: 20,
		full_name: "org/repo",
		private: true,
		default_branch: "main",
	};
	vi.mocked(service.getGitAppSetup).mockResolvedValue(ready);
	vi.mocked(service.listGitAppRepositories).mockResolvedValue({
		...ready,
		repositories: [repository],
	});
	vi.mocked(service.selectGitAppRepository).mockResolvedValue({
		...ready,
		stage: "ready",
		repositories: [repository],
	});
	const onReady = vi.fn();
	render(
		<GitHubAppSetup
			onReady={onReady}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	await user.click(
		await screen.findByRole("combobox", { name: "Installation" }),
	);
	await user.click(screen.getByRole("option", { name: "org" }));
	await user.click(screen.getByRole("combobox", { name: "Repository" }));
	await user.click(screen.getByRole("option", { name: /org\/repo/ }));
	await user.click(
		screen.getByRole("button", { name: "Use Selected Repository" }),
	);
	await waitFor(() => expect(onReady).toHaveBeenCalledWith("id", repository));
});

it("keeps an uncertain registration in recovery instead of offering another create", async () => {
	const user = userEvent.setup();
	vi.mocked(service.getGitAppSetup).mockResolvedValue({
		...ready,
		app_name: null,
		stage: "registration_needs_review",
	});
	render(
		<GitHubAppSetup
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	await screen.findByText(/Registration may have completed/);
	expect(
		screen.queryByRole("button", { name: /^Create GitHub App$/ }),
	).not.toBeInTheDocument();
	await user.click(screen.getByRole("combobox", { name: "Setup Method" }));
	expect(
		screen.getByRole("option", { name: "Use Existing App" }),
	).toBeVisible();
	expect(
		screen.queryByRole("option", { name: "Create a New App" }),
	).not.toBeInTheDocument();
});

it("removes an expired setup instead of offering unusable actions", async () => {
	const user = userEvent.setup();
	vi.mocked(service.getGitAppSetup).mockResolvedValue({
		...ready,
		stage: "authorization",
		expires_at: "2020-01-01T00:00:00Z",
	});
	vi.mocked(service.deleteGitAppSetup).mockResolvedValue(undefined);
	const onMigrated = vi.fn();
	render(
		<GitHubAppSetup
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			onRepositoryReset={onMigrated}
			connectedWithApp={false}
		/>,
	);
	await screen.findByText(/Setup Expired/);
	expect(
		screen.queryByLabelText("Installation", { exact: true }),
	).not.toBeInTheDocument();
	expect(
		screen.queryByRole("button", { name: "Authorize With GitHub" }),
	).not.toBeInTheDocument();
	const removeButton = screen.getByRole("button", { name: "Remove Setup" });
	await user.click(removeButton);
	expect(
		screen.getByRole("alertdialog", { name: "Remove GitHub App Setup?" }),
	).toBeVisible();
	expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
	await user.keyboard("{Escape}");
	expect(service.deleteGitAppSetup).not.toHaveBeenCalled();
	expect(removeButton).toHaveFocus();
	await user.click(removeButton);
	await user.click(
		screen.getByRole("button", { name: "Remove Permanently" }),
	);
	await waitFor(() =>
		expect(service.deleteGitAppSetup).toHaveBeenCalledWith("id"),
	);
	expect(onMigrated).toHaveBeenCalled();
	expect(
		await screen.findByRole("button", { name: /^Create GitHub App$/ }),
	).toBeVisible();
});

it("shows callback failures without changing a working connection", async () => {
	vi.mocked(service.takeGitAppCallback).mockImplementation(() => {
		throw new Error("GitHub authorization was cancelled");
	});
	const onMigrated = vi.fn();
	render(
		<GitHubAppSetup
			onReady={vi.fn()}
			onMigrated={onMigrated}
			connectedWithApp={false}
		/>,
	);
	expect(await screen.findByRole("alert")).toHaveTextContent("cancelled");
	expect(onMigrated).not.toHaveBeenCalled();
});

it("requests write access only when Workspace Sync is explicitly enabled", async () => {
	const user = userEvent.setup();
	render(
		<GitHubAppSetup
			purpose="solution"
			sourceOrganizationId="organization"
			initialSetup={null}
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	const write = await screen.findByRole("switch", {
		name: "Allow Workspace Sync",
	});
	expect(write).not.toBeChecked();
	await user.click(write);
	await user.type(screen.getByLabelText("GitHub Owner"), "acme");
	await user.click(screen.getByRole("button", { name: "Create GitHub App" }));
	expect(service.createGitApp).toHaveBeenCalledWith(
		expect.objectContaining({
			allow_workspace_write: true,
			organization_id: "organization",
			public: false,
			workflows: false,
		}),
	);
});
