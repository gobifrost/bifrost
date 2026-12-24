import { beforeEach, expect, it, vi } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { GitHubAppSetup } from "./GitHubAppSetup";
import * as service from "@/services/githubGitApp";

vi.mock("@/components/forms/OrganizationSelect", () => ({
	OrganizationSelect: ({ id, value }: { id: string; value: string }) => (
		<select id={id} defaultValue={value}>
			<option value="home">Home</option>
		</select>
	),
}));
vi.mock("@/services/githubGitApp", () => ({
	getGitAppSetup: vi.fn(),
	saveGitAppConnection: vi.fn(),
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
	allow_workspace_write: true,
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
		await screen.findByRole("combobox", { name: "GitHub Account" }),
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
	await user.click(
		screen.getByRole("combobox", { name: "GitHub App Registration" }),
	);
	expect(
		screen.getByRole("option", { name: "Import an Unmanaged App" }),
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
		screen.queryByLabelText("GitHub Account", { exact: true }),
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

it("refreshes once on return from GitHub and drops the previous account", async () => {
	const user = userEvent.setup();
	const setup = {
		...ready,
		install_url: "https://github.com/apps/example/installations/new",
	};
	vi.mocked(service.getGitAppSetup).mockResolvedValue(setup);
	vi.mocked(service.listGitAppRepositories).mockResolvedValue({
		...setup,
		repositories: [
			{
				id: 20,
				full_name: "org/repo",
				private: true,
				default_branch: "main",
			},
		],
	});
	vi.mocked(service.refreshGitAppInstallations).mockResolvedValue({
		...setup,
		stage: "installation",
		installations: [],
	});
	const reset = vi.fn();
	render(
		<GitHubAppSetup
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			onRepositoryReset={reset}
			connectedWithApp={false}
		/>,
	);
	await user.click(
		await screen.findByRole("combobox", { name: "GitHub Account" }),
	);
	await user.click(screen.getByRole("option", { name: "org" }));
	await user.click(screen.getByRole("combobox", { name: "Repository" }));
	await user.click(screen.getByRole("option", { name: /org\/repo/ }));
	expect(
		screen.getByRole("button", { name: "Use Selected Repository" }),
	).toBeEnabled();
	reset.mockClear();
	fireEvent.focus(window);
	expect(service.refreshGitAppInstallations).not.toHaveBeenCalled();
	const install = screen.getByRole("link", {
		name: "Install or Configure App",
	});
	install.addEventListener("click", (event) => event.preventDefault(), {
		once: true,
	});
	await user.click(install);
	fireEvent.focus(window);
	fireEvent(document, new Event("visibilitychange"));
	expect(
		await screen.findByText(/No installations are visible/),
	).toBeVisible();
	expect(service.refreshGitAppInstallations).toHaveBeenCalledExactlyOnceWith(
		"id",
	);
	expect(reset).toHaveBeenCalledOnce();
	expect(
		screen.queryByRole("combobox", { name: "Repository" }),
	).not.toBeInTheDocument();
});

it("hides stale access after refresh fails and lets the user retry", async () => {
	const user = userEvent.setup();
	vi.mocked(service.getGitAppSetup).mockResolvedValue(ready);
	vi.mocked(service.refreshGitAppInstallations)
		.mockRejectedValueOnce(new Error("GitHub unavailable"))
		.mockResolvedValueOnce(ready);
	render(
		<GitHubAppSetup
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	const refresh = await screen.findByRole("button", {
		name: "Refresh Access",
	});
	await user.click(refresh);
	expect(await screen.findByRole("alert")).toHaveTextContent(
		"GitHub unavailable",
	);
	expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
	expect(
		screen.getByRole("button", { name: "Reauthorize Account" }),
	).toBeVisible();
	await user.click(refresh);
	expect(
		await screen.findByRole("combobox", { name: "GitHub Account" }),
	).toBeEnabled();
	expect(screen.getByRole("combobox", { name: "Repository" })).toBeDisabled();
});

it("keeps registration permissions independent", async () => {
	const user = userEvent.setup();
	render(
		<GitHubAppSetup
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	await user.click(await screen.findByText("Advanced Permissions"));
	await user.click(
		screen.getByRole("switch", { name: /Allow Installation/ }),
	);
	expect(
		screen.getByRole("switch", { name: /Allow Changes/ }),
	).not.toBeChecked();
	await user.type(screen.getByLabelText("GitHub Owner"), "org");
	await user.click(screen.getByRole("button", { name: "Create GitHub App" }));
	expect(service.createGitApp).toHaveBeenCalledWith(
		expect.objectContaining({ public: true, workflows: false }),
	);
});

it("lists installations before authorization without offering a binding", async () => {
	const draft = {
		...ready,
		stage: "authorization" as const,
		installations: [],
	};
	vi.mocked(service.getGitAppSetup).mockResolvedValue(draft);
	vi.mocked(service.refreshGitAppInstallations).mockResolvedValue({
		...draft,
		installations: ready.installations,
	});
	render(
		<GitHubAppSetup
			connectedWithApp={false}
			onReady={vi.fn()}
			onMigrated={vi.fn()}
		/>,
	);
	expect(await screen.findByText("Installation #10")).toBeVisible();
	expect(
		screen.getByRole("button", { name: "Authorize With GitHub" }),
	).toBeEnabled();
	expect(
		screen.queryByRole("combobox", { name: "Repository" }),
	).not.toBeInTheDocument();
	expect(service.listGitAppRepositories).not.toHaveBeenCalled();
});

it("saves an authorized Workspace draft without picking or binding a repository", async () => {
	const user = userEvent.setup();
	const saved = vi.fn(),
		bind = vi.fn();
	vi.mocked(service.getGitAppSetup).mockResolvedValue({
		...ready,
		installations: [...ready.installations, { id: 11, account: "other" }],
	});
	render(
		<GitHubAppSetup
			connectedWithApp={false}
			homeScope="home"
			onConnectionSaved={saved}
			onReady={bind}
			onMigrated={vi.fn()}
		/>,
	);
	await user.click(
		await screen.findByRole("radio", { name: "Save as Connection" }),
	);
	expect(
		screen.queryByRole("combobox", { name: "Repository" }),
	).not.toBeInTheDocument();
	expect(
		screen.getByRole("switch", { name: "Allow Future Workspace Sync" }),
	).not.toBeChecked();
	await user.click(screen.getByRole("combobox", { name: "GitHub Account" }));
	await user.click(screen.getByRole("option", { name: "other" }));
	await user.click(screen.getByRole("button", { name: "Save Connection" }));
	expect(service.saveGitAppConnection).toHaveBeenCalledWith({
		setup_id: "id",
		installation_id: 11,
		organization_id: "home",
		allow_workspace_write: false,
		name: undefined,
	});
	expect(service.listGitAppRepositories).not.toHaveBeenCalled();
	expect(service.selectGitAppRepository).not.toHaveBeenCalled();
	expect(bind).not.toHaveBeenCalled();
	expect(saved).toHaveBeenCalledOnce();
});

it("refreshes a deferred return when the setup becomes visible", async () => {
	vi.mocked(service.getGitAppSetup).mockResolvedValue(ready);
	vi.mocked(service.refreshGitAppInstallations).mockResolvedValue({
		...ready,
		stage: "installation",
		installations: [],
	});
	const props = {
		connectedWithApp: false,
		onReady: vi.fn(),
		onMigrated: vi.fn(),
	};
	const view = render(<GitHubAppSetup {...props} />);
	await screen.findByText("Installation #10");
	view.rerender(<GitHubAppSetup {...props} hidden />);
	fireEvent.focus(window);
	expect(service.refreshGitAppInstallations).not.toHaveBeenCalled();
	view.rerender(<GitHubAppSetup {...props} />);
	expect(
		await screen.findByText(/No installations are visible/),
	).toBeVisible();
	expect(service.refreshGitAppInstallations).toHaveBeenCalledOnce();
});

it("expires a setup while away without reusing stale grants", async () => {
	vi.mocked(service.getGitAppSetup).mockResolvedValue(ready);
	render(
		<GitHubAppSetup
			connectedWithApp={false}
			onReady={vi.fn()}
			onMigrated={vi.fn()}
		/>,
	);
	await screen.findByText("Installation #10");
	const now = vi.spyOn(Date, "now").mockReturnValue(Date.parse("2030-01-02"));
	try {
		fireEvent.focus(window);
		expect(await screen.findByText("Setup Expired")).toBeVisible();
		expect(service.refreshGitAppInstallations).not.toHaveBeenCalled();
		expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
	} finally {
		now.mockRestore();
	}
});

it("resumes a pending Solution installation in inventory under its original scope", async () => {
	const draft = {
		...ready,
		purpose: "solution" as const,
		source_organization_id: "home",
		stage: "authorization" as const,
	};
	vi.mocked(service.getGitAppSetup).mockResolvedValue(draft);
	vi.mocked(service.refreshGitAppInstallations).mockResolvedValue(draft);
	render(
		<GitHubAppSetup
			purpose="solution"
			homeScope="another"
			hideRegistration
			connectedWithApp={false}
			onReady={vi.fn()}
			onMigrated={vi.fn()}
		/>,
	);
	expect(await screen.findByText("Installation #10")).toBeVisible();
	expect(screen.getByLabelText("Bifrost Organization")).toHaveValue("home");
	expect(
		screen.getByRole("button", { name: "Authorize With GitHub" }),
	).toBeVisible();
	expect(screen.queryByLabelText("Private Key")).not.toBeInTheDocument();
});
