import { beforeEach, expect, it, vi } from "vitest";
import {
	within,
	render,
	screen,
	waitFor,
	fireEvent,
} from "@testing-library/react";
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
	reuseSolutionGitApp: vi.fn(),
	submitGitAppManifest: vi.fn(),
	authorizeGitApp: vi.fn(),
	openGitAppAuthorization: vi.fn(),
	refreshGitAppInstallations: vi.fn(),
	listGitAppRepositories: vi.fn(),
	selectGitAppRepository: vi.fn(),
}));
const ready = {
	registration_saved: false,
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
	vi.mocked(service.refreshGitAppInstallations).mockImplementation(
		async () => (await service.getGitAppSetup())!,
	);
	vi.mocked(service.takeGitAppCallback).mockResolvedValue(null);
});

it("routes a Solution callback even when workspace Git is already connected", async () => {
	vi.mocked(service.takeGitAppCallback).mockResolvedValue({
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
			connect_installations: false,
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
		await screen.findByRole("button", { name: "Repositories for org" }),
	);
	await user.click(screen.getByRole("combobox", { name: "Repository" }));
	await user.click(screen.getByRole("option", { name: /org\/repo/ }));
	await user.click(
		screen.getByRole("button", { name: "Use Selected Repository" }),
	);
	await waitFor(() => expect(onReady).toHaveBeenCalledWith("id", repository));
});

it("keeps an uncertain registration in recovery instead of offering another create", async () => {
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
	expect(screen.queryByText("Import an Unmanaged App")).toBeNull();
	expect(screen.queryByLabelText("App ID")).toBeNull();
});

it("reconnects a selected registration without identifiers or secret entry", async () => {
	const user = userEvent.setup();
	const expired = {
		...ready,
		expires_at: "2020-01-01",
		registration_saved: true,
		recovery: "reauthorize" as const,
	};
	vi.mocked(service.getGitAppSetup).mockResolvedValue({
		...expired,
		other_setups: [
			{ ...expired, setup_id: "earlier", app_name: "Previous App" },
		],
	});
	vi.mocked(service.authorizeGitApp).mockResolvedValue({
		authorization_url: "https://github.com/login/oauth/authorize",
	});
	render(
		<GitHubAppSetup
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	const earlier = await screen.findByRole("group", { name: "Previous App" });
	expect(within(earlier).getByText("Authorization Required")).toBeVisible();
	expect(
		within(earlier).getByRole("button", { name: "Remove Connection" }),
	).toBeVisible();
	expect(screen.queryByText("Setup Expired")).toBeNull();
	await user.click(
		within(earlier).getByRole("button", { name: "Reconnect" }),
	);
	expect(service.authorizeGitApp).toHaveBeenCalledWith("earlier");
	expect(screen.queryByLabelText("App ID")).toBeNull();
	expect(screen.queryByLabelText("New Client Secret")).toBeNull();
});

it("uses the saved registration in the same scope before offering credential recovery", async () => {
	const user = userEvent.setup();
	vi.mocked(service.getGitAppSetup).mockResolvedValue({
		...ready,
		app_id: 42,
		expires_at: "2020-01-01",
		recovery: "replace_credentials",
	});
	vi.mocked(service.reuseSolutionGitApp).mockResolvedValue({
		...ready,
		setup_id: "fresh",
	});
	vi.mocked(service.authorizeGitApp).mockResolvedValue({
		authorization_url: "https://github.com/login/oauth/authorize",
	});
	render(
		<GitHubAppSetup
			homeScope="home"
			connections={["other", "home"].map((organization_id) => ({
				organization_id,
				id: organization_id,
				app_id: 42,
				enabled: true,
				app_name: "App",
				installation_id: 1,
				repositories: [],
				auth_kind: "app" as const,
				can_write: false,
				workspace_bound: false,
				webhook_enabled: true,
			}))}
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	await user.click(await screen.findByRole("button", { name: "Reconnect" }));
	expect(service.reuseSolutionGitApp).toHaveBeenCalledWith("home", "home");
	expect(service.authorizeGitApp).toHaveBeenCalledWith("fresh");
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
	await user.click(screen.getByRole("button", { name: "Remove Setup Only" }));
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
			homeScope="organization"
			initialSetup={null}
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	await user.click(await screen.findByText("Advanced Permissions"));
	const write = await screen.findByRole("switch", {
		name: "Request Repository Write Access",
	});
	expect(write).not.toBeChecked();
	await user.click(write);
	await user.type(screen.getByLabelText("GitHub Owner"), "acme");
	await user.click(screen.getByRole("button", { name: "Create GitHub App" }));
	expect(service.createGitApp).toHaveBeenCalledWith(
		expect.objectContaining({
			allow_workspace_write: true,
			connect_installations: true,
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
	vi.mocked(service.refreshGitAppInstallations)
		.mockResolvedValueOnce(setup)
		.mockResolvedValue({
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
		await screen.findByRole("button", { name: "Repositories for org" }),
	);
	await user.click(screen.getByRole("combobox", { name: "Repository" }));
	await user.click(screen.getByRole("option", { name: /org\/repo/ }));
	expect(
		screen.getByRole("button", { name: "Use Selected Repository" }),
	).toBeEnabled();
	reset.mockClear();
	vi.mocked(service.refreshGitAppInstallations).mockClear();
	await user.click(
		screen.getByRole("button", { name: "Manage GitHub Access" }),
	);
	const install = screen.getByRole("link", {
		name: "Install on Another Account",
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
		.mockResolvedValueOnce(ready)
		.mockRejectedValueOnce(new Error("GitHub unavailable"))
		.mockResolvedValueOnce(ready);
	render(
		<GitHubAppSetup
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	await screen.findByText("org");
	fireEvent.focus(window);
	expect(await screen.findByRole("alert")).toHaveTextContent(
		"GitHub unavailable",
	);
	expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
	expect(screen.getByRole("button", { name: "Reconnect" })).toBeVisible();
	await user.click(screen.getByRole("button", { name: "Try Again" }));
	expect(
		await screen.findByRole("button", { name: "Repositories for org" }),
	).toBeEnabled();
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
	expect(await screen.findByText("org")).toBeVisible();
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
	await screen.findByText("other");
	expect(
		screen.queryByText(
			/Installation #|Refresh Access|Save Connection|Allow Future Workspace Sync/,
		),
	).not.toBeInTheDocument();
	await user.click(screen.getByRole("button", { name: "Connect other" }));
	expect(service.saveGitAppConnection).toHaveBeenCalledWith({
		setup_id: "id",
		installation_id: 11,
		organization_id: "home",
		allow_workspace_write: false,
		name: "other",
	});
	expect(service.listGitAppRepositories).not.toHaveBeenCalled();
	expect(service.selectGitAppRepository).not.toHaveBeenCalled();
	expect(bind).not.toHaveBeenCalled();
	expect(saved).toHaveBeenCalledOnce();
});

it("refreshes a deferred return when the setup becomes visible", async () => {
	vi.mocked(service.getGitAppSetup).mockResolvedValue(ready);
	vi.mocked(service.refreshGitAppInstallations)
		.mockResolvedValueOnce(ready)
		.mockResolvedValue({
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
	await screen.findByText("org");
	vi.mocked(service.refreshGitAppInstallations).mockClear();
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
	await screen.findByText("org");
	vi.mocked(service.refreshGitAppInstallations).mockClear();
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
	expect(await screen.findByText("org")).toBeVisible();
	expect(screen.getByLabelText("Bifrost Organization")).toHaveValue("home");
	expect(
		screen.getByRole("button", { name: "Authorize With GitHub" }),
	).toBeVisible();
	expect(screen.queryByLabelText("Private Key")).not.toBeInTheDocument();
});

it("requests automatic connection in the chosen scope without write access", async () => {
	const user = userEvent.setup();
	render(
		<GitHubAppSetup
			purpose="solution"
			homeScope="home"
			sourceOrganizationId="other"
			initialSetup={null}
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	await user.click(await screen.findByText("Advanced Permissions"));
	expect(
		screen.queryByRole("switch", {
			name: "Request Repository Write Access",
		}),
	).toBeNull();
	await user.type(screen.getByLabelText("GitHub Owner"), "acme");
	await user.click(screen.getByRole("button", { name: "Create GitHub App" }));
	expect(service.createGitApp).toHaveBeenCalledWith(
		expect.objectContaining({
			organization_id: "other",
			connect_installations: true,
			allow_workspace_write: false,
			workflows: false,
		}),
	);
});

it("finishes automatically on return when installation follows authorization", async () => {
	const saved = vi.fn();
	const setup = {
		...ready,
		purpose: "solution" as const,
		stage: "installation" as const,
		source_organization_id: "home",
		installations: [],
		install_url: "https://github.com/apps/example/installations/new",
	};
	vi.mocked(service.refreshGitAppInstallations).mockResolvedValue({
		...setup,
		stage: "connected",
	});
	render(
		<GitHubAppSetup
			purpose="solution"
			homeScope="home"
			sourceOrganizationId="home"
			initialSetup={setup}
			onConnectionSaved={saved}
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	await screen.findByText(/Install App on GitHub/i);
	fireEvent.focus(window);
	await waitFor(() => expect(saved).toHaveBeenCalledOnce());
	expect(service.saveGitAppConnection).not.toHaveBeenCalled();
	expect(service.listGitAppRepositories).not.toHaveBeenCalled();
	expect(
		screen.queryByRole("region", { name: "GitHub App Setup" }),
	).toBeNull();
});

it("recovers an erased registration without asking for GitHub IDs", async () => {
	const user = userEvent.setup();
	vi.mocked(service.getGitAppSetup).mockResolvedValue({
		...ready,
		expires_at: "2020-01-01",
		recovery: "replace_credentials",
	});
	render(
		<GitHubAppSetup
			onReady={vi.fn()}
			onMigrated={vi.fn()}
			connectedWithApp={false}
		/>,
	);
	await user.click(
		await screen.findByRole("button", { name: "Replace Credentials" }),
	);
	expect(screen.queryByLabelText("App ID")).toBeNull();
	expect(screen.queryByLabelText("Client ID")).toBeNull();
	expect(screen.getByLabelText("New Client Secret")).toHaveAttribute(
		"type",
		"password",
	);
	expect(screen.getByLabelText("New Private Key (.pem)")).toHaveAttribute(
		"type",
		"file",
	);
	expect(
		screen.getByRole("button", { name: "Continue to GitHub" }),
	).toBeDisabled();
});

it("offers one installation and authorization action for a new registration with no accounts", async () => {
	const draft = {
		...ready,
		stage: "authorization" as const,
		registration_saved: true,
		installations: [],
		install_url: "https://github.com/apps/example/installations/new",
	};
	vi.mocked(service.getGitAppSetup).mockResolvedValue(draft);
	render(
		<GitHubAppSetup
			connectedWithApp={false}
			onReady={vi.fn()}
			onMigrated={vi.fn()}
		/>,
	);
	expect(
		await screen.findByRole("button", { name: "Install & Authorize" }),
	).toBeEnabled();
	expect(
		screen.queryByRole("button", { name: "Authorize With GitHub" }),
	).toBeNull();
});

it.each([10, 99])(
	"only connects a returned account verified by GitHub (%i)",
	async (installation) => {
		vi.mocked(service.takeGitAppCallback).mockResolvedValue({
			code: "code",
			state: "oauth.signed",
			installation,
		});
		vi.mocked(service.completeGitAppCallback).mockResolvedValue({
			...ready,
			purpose: "solution",
			source_organization_id: "selected",
		});
		vi.mocked(service.saveGitAppConnection).mockResolvedValue({
			id: "added",
		} as Awaited<ReturnType<typeof service.saveGitAppConnection>>);
		const resume = vi.fn();
		render(
			<GitHubAppSetup
				onPurposeDetected={resume}
				onReady={vi.fn()}
				onMigrated={vi.fn()}
				connectedWithApp={true}
			/>,
		);
		await waitFor(() => expect(resume).toHaveBeenCalledOnce());
		if (installation === 10) {
			expect(service.saveGitAppConnection).toHaveBeenCalledWith({
				setup_id: "id",
				installation_id: 10,
				organization_id: "selected",
				name: "org",
				allow_workspace_write: false,
			});
			expect(resume).toHaveBeenCalledWith(
				"solution",
				expect.objectContaining({
					stage: "connected",
					source_id: "added",
				}),
			);
		} else expect(service.saveGitAppConnection).not.toHaveBeenCalled();
	},
);
