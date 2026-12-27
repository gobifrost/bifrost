import { beforeEach, expect, it, vi } from "vitest";
import { fireEvent, waitFor } from "@testing-library/react";
import { useState } from "react";
import { renderWithProviders, screen } from "@/test-utils";
import userEvent from "@testing-library/user-event";
import {
	listGitHubConnections,
	renameGitHubConnection,
	disconnectSolutionGitSource,
	removeSolutionGitSource,
	configureGitAppWebhook,
	reuseSolutionGitApp,
	getInstallationSettings,
	authorizeGitApp,
} from "@/services/githubGitApp";
import { GitHubConnections } from "./GitHubConnections";

function ManagedConnections() {
	const [open, setOpen] = useState(false);
	return (
		<GitHubConnections onClose={vi.fn()} open={open} setOpen={setOpen} />
	);
}

vi.mock("@/hooks/useOrganizations", () => ({
	useOrganizations: () => ({
		data: [
			{ id: "home", name: "Home" },
			{ id: "second", name: "Customer" },
		],
	}),
}));
vi.mock("@/hooks/useOrganizationName", () => ({
	useOrganizationName: () => (id: string | null) =>
		id === null ? "Global" : id === "home" ? "Home" : "Customer",
}));
vi.mock("@/contexts/AuthContext", () => ({
	useAuth: () => ({ user: { organizationId: "home" } }),
}));
vi.mock("@/components/forms/OrganizationSelect", () => ({
	OrganizationSelect: ({
		value,
		onChange,
	}: {
		value: string | null;
		onChange: (value: string | null) => void;
	}) => (
		<select
			aria-label="Source Organization"
			value={value ?? "global"}
			onChange={(event) =>
				onChange(
					event.target.value === "global" ? null : event.target.value,
				)
			}
		>
			<option value="home">Home</option>
			<option value="global">Global</option>
		</select>
	),
}));
vi.mock("./GitHubAppSetup", () => ({
	GitHubAppSetup: ({ hideRegistration }: { hideRegistration?: boolean }) =>
		hideRegistration ? null : <p>Setup</p>,
}));
vi.mock("@/services/githubGitApp", async (importOriginal) => ({
	...(await importOriginal<typeof import("@/services/githubGitApp")>()),
	listGitHubConnections: vi.fn(),
	renameGitHubConnection: vi.fn(),
	disconnectSolutionGitSource: vi.fn(),
	removeSolutionGitSource: vi.fn(),
	reuseSolutionGitApp: vi.fn(),
	getInstallationSettings: vi.fn(),
	authorizeGitApp: vi.fn(),
	openGitAppAuthorization: vi.fn(),
	configureGitAppWebhook: vi.fn(),
}));

beforeEach(() => {
	vi.resetAllMocks();
	vi.mocked(getInstallationSettings).mockResolvedValue({
		url: "https://github.com/settings/installations/1",
	});
	vi.mocked(listGitHubConnections).mockResolvedValue({
		connections: [
			{
				id: "source",
				name: "Team",
				workspace_bound: false,
				can_write: false,
				enabled: true,
				webhook_enabled: false,
				auth_kind: "app",
				organization_id: "home",
				app_name: "App",
				installation_id: 1,
				repositories: [
					{
						id: 2,
						full_name: "acme/private",
						private: true,
						default_branch: "main",
					},
				],
			},
		],
	});
});

it("disconnects a source without changing its installed Solution bindings", async () => {
	renderWithProviders(<ManagedConnections />);
	const user = userEvent.setup();
	await user.click(await screen.findByRole("button", { name: /^App.*Home/ }));
	await user.click(
		await screen.findByRole("button", { name: "Manage access for Team" }),
	);
	await user.click(
		await screen.findByRole("menuitem", { name: "Disconnect" }),
	);
	expect(disconnectSolutionGitSource).toHaveBeenCalledWith("source", "home");
});

it("groups App installations by App and scope, then manages the selected account", async () => {
	vi.mocked(listGitHubConnections).mockResolvedValue({
		connections: [
			{
				id: "acme-personal",
				app_id: 77,
				name: "Acme App",
				workspace_bound: false,
				can_write: true,
				enabled: true,
				webhook_enabled: false,
				auth_kind: "app",
				organization_id: "home",
				app_name: "Acme App",
				installation_id: 1,
				installation_account: "octo-personal",
				repositories: [
					{
						id: 2,
						full_name: "octo-personal/private",
						private: true,
						default_branch: "main",
					},
				],
				solution_bindings: [
					{
						id: "solution-1",
						name: "Private Solution",
						repository: "octo-personal/private",
					},
				],
			},
			{
				id: "acme-org",
				app_id: 77,
				name: "Acme App",
				workspace_bound: false,
				can_write: false,
				enabled: true,
				webhook_enabled: false,
				auth_kind: "app",
				organization_id: "home",
				app_name: "Acme App",
				installation_id: 2,
				installation_account: "octo-org",
				repositories: [],
			},
		],
	});
	const user = userEvent.setup();
	renderWithProviders(<ManagedConnections />);

	const card = await screen.findByRole("group", {
		name: "Acme App · Home",
	});
	expect(card).toHaveAttribute("data-state", "closed");
	expect(
		screen.getAllByRole("group", { name: "Acme App · Home" }),
	).toHaveLength(1);

	expect(screen.queryByText(/Installed on/i)).toBeNull();
	await user.click(
		screen.getByRole("button", {
			name: "Manage connection for Acme App · Home",
		}),
	);
	expect(
		screen.getByRole("menuitem", { name: "Add Installation" }),
	).toBeVisible();
	expect(
		screen.getByRole("menuitem", { name: "Revoke Authorization" }),
	).toBeVisible();
	await user.keyboard("{Escape}");
	const trigger = screen.getByRole("button", {
		name: /Acme App.*2 Installations/,
	});
	trigger.focus();
	await user.keyboard("{Enter}");
	expect(trigger).toHaveAttribute("aria-expanded", "true");
	expect(card).toHaveAttribute("data-state", "open");
	expect(screen.getByText("octo-personal")).toBeVisible();
	expect(screen.getByText("octo-org")).toBeVisible();
	expect(screen.getByText(/octo-personal\/private/)).toBeVisible();
	expect(screen.getByText("Private Solution")).toBeVisible();
	expect(screen.queryByText(/Installation #/)).not.toBeInTheDocument();

	await user.click(
		screen.getByRole("button", {
			name: "Manage access for octo-personal",
		}),
	);
	expect(reuseSolutionGitApp).not.toHaveBeenCalled();
	expect(
		screen.getByRole("menuitem", { name: "Manage on GitHub" }),
	).toBeVisible();
	expect(
		screen.queryByRole("menuitem", {
			name: /Use GitHub Repository Access|Reconnect Account/,
		}),
	).toBeNull();
	expect(screen.queryByText(/original selection/)).toBeNull();
	expect(authorizeGitApp).not.toHaveBeenCalled();
});

it("removes a disconnected source and its saved App credentials", async () => {
	vi.mocked(listGitHubConnections).mockResolvedValue({
		connections: [
			{
				id: "source",
				name: "Team",
				workspace_bound: false,
				can_write: false,
				enabled: false,
				webhook_enabled: false,
				auth_kind: "app",
				organization_id: "home",
				app_name: "App",
				installation_id: 1,
				repositories: [],
			},
		],
	});
	vi.mocked(removeSolutionGitSource).mockResolvedValue(undefined);
	renderWithProviders(
		<GitHubConnections onClose={vi.fn()} open={false} setOpen={vi.fn()} />,
	);
	const user = userEvent.setup();
	await user.click(await screen.findByRole("button", { name: /^App.*Home/ }));
	await user.click(
		await screen.findByRole("button", { name: "Remove from Bifrost" }),
	);
	await user.click(
		screen.getByRole("button", { name: "Remove Permanently" }),
	);
	await waitFor(() =>
		expect(removeSolutionGitSource).toHaveBeenCalledWith("source", "home"),
	);
});

it("renames an existing connection without changing its repository grants", async () => {
	const { user } = renderWithProviders(
		<GitHubConnections onClose={vi.fn()} open={false} setOpen={vi.fn()} />,
	);
	await user.click(await screen.findByRole("button", { name: /^App.*Home/ }));
	await user.click(
		await screen.findByRole("button", { name: "Manage access for Team" }),
	);
	await user.click(await screen.findByRole("menuitem", { name: "Rename" }));
	const input = screen.getByLabelText("Connection Name");
	await user.clear(input);
	await user.type(input, "Production");
	await user.click(screen.getByRole("button", { name: "Save Name" }));
	expect(renameGitHubConnection).toHaveBeenCalledWith(
		"source",
		"home",
		"Production",
	);
});

it("stores an App webhook secret and shows the public callback URL", async () => {
	vi.mocked(configureGitAppWebhook).mockResolvedValue({
		source: {
			id: "source",
			name: "Team",
			workspace_bound: false,
			can_write: false,
			enabled: true,
			webhook_enabled: true,
			auth_kind: "app",
			organization_id: "home",
			app_name: "App",
			installation_id: 1,
			repositories: [],
		},
		webhook_url: "https://bifrost.example/api/github/webhook",
	});
	renderWithProviders(
		<GitHubConnections onClose={vi.fn()} open={false} setOpen={vi.fn()} />,
	);
	const user = userEvent.setup();
	await user.click(await screen.findByRole("button", { name: /^App.*Home/ }));
	await user.click(
		await screen.findByRole("button", { name: "Manage access for Team" }),
	);
	await user.click(
		await screen.findByRole("menuitem", { name: "Restore Webhook" }),
	);
	await user.type(
		screen.getByLabelText("Webhook Secret"),
		"a-secure-webhook-secret",
	);
	await user.click(
		screen.getByRole("button", { name: "Save Webhook Secret" }),
	);
	await waitFor(() =>
		expect(configureGitAppWebhook).toHaveBeenCalledWith(
			"source",
			"home",
			"a-secure-webhook-secret",
		),
	);
	expect(
		screen.getByDisplayValue("https://bifrost.example/api/github/webhook"),
	).toBeVisible();
});

it("shows all authorized scopes together and acts on the selected connection's organization", async () => {
	const {
		connections: [source],
	} = await listGitHubConnections();
	vi.mocked(listGitHubConnections).mockResolvedValue({
		connections: [
			source,
			{
				...source,
				id: "other",
				organization_id: "second",
				name: "Other",
			},
			{ ...source, id: "global", name: "Catalog", organization_id: null },
		],
	});
	const { user } = renderWithProviders(
		<GitHubConnections onClose={vi.fn()} open={false} setOpen={vi.fn()} />,
	);
	expect(await screen.findByText("Customer")).toBeVisible();
	expect(screen.getByText("Home")).toBeVisible();
	expect(screen.getByText("Global")).toBeVisible();
	expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
	await user.click(
		await screen.findByRole("button", { name: /^App.*Customer/ }),
	);
	await user.click(
		screen.getByRole("button", { name: "Manage access for Other" }),
	);
	await user.click(screen.getByRole("menuitem", { name: "Disconnect" }));
	expect(disconnectSolutionGitSource).toHaveBeenCalledWith("other", "second");
});
it("assigns the organization only during connection setup", async () => {
	renderWithProviders(
		<GitHubConnections
			requestedScope="global"
			open
			setOpen={vi.fn()}
			onClose={vi.fn()}
		/>,
	);
	expect(
		screen.getByRole("combobox", { name: "Source Organization" }),
	).toHaveValue("global");
	expect((await screen.findAllByText("Team"))[0]).toBeVisible();
});

it("defaults to App setup and clears the token when switching back", async () => {
	const user = userEvent.setup();
	renderWithProviders(
		<GitHubConnections onClose={vi.fn()} open setOpen={vi.fn()} />,
	);
	const toggle = screen.getByRole("switch", {
		name: "Use a Personal Access Token",
	});
	expect(toggle).not.toBeChecked();
	expect(screen.getByText("Setup")).toBeVisible();
	await user.click(toggle);
	expect(screen.queryByText("Setup")).not.toBeInTheDocument();
	await user.type(screen.getByLabelText("Personal Access Token"), "fixture");
	await user.click(toggle);
	expect(screen.getByText("Setup")).toBeVisible();
	await user.click(toggle);
	expect(screen.getByLabelText("Personal Access Token")).toHaveValue("");
});

it("opens the token form directly from a Solution setup link", () => {
	renderWithProviders(
		<GitHubConnections
			onClose={vi.fn()}
			open
			setOpen={vi.fn()}
			initialAuth="token"
		/>,
	);
	expect(
		screen.getByRole("switch", { name: "Use a Personal Access Token" }),
	).toBeChecked();
	expect(screen.getByLabelText("Personal Access Token")).toBeVisible();
});

it("reuses the scoped App and refuses an unexpected installation destination", async () => {
	vi.mocked(reuseSolutionGitApp).mockResolvedValue({
		setup_id: "s",
		stage: "authorization",
		purpose: "solution",
		registration_saved: false,
		allow_workspace_write: false,
		expires_at: "2030-01-01",
		installations: [],
		repositories: [],
		install_url: "https://other.example/apps/team/installations/new",
	});
	const user = userEvent.setup();
	renderWithProviders(<ManagedConnections />);
	await user.click(
		await screen.findByRole("button", {
			name: "Manage connection for App · Home",
		}),
	);
	await user.click(
		screen.getByRole("menuitem", { name: "Add Installation" }),
	);
	expect(reuseSolutionGitApp).toHaveBeenCalledWith("home", "source");
	expect(await screen.findByRole("alert")).toHaveTextContent(
		"installation link",
	);
	expect(authorizeGitApp).not.toHaveBeenCalled();
});

it("opens settings for the exact account and keeps managed webhooks out of recovery", async () => {
	const {
		connections: [source],
	} = await listGitHubConnections();
	vi.mocked(listGitHubConnections).mockResolvedValue({
		connections: [{ ...source, webhook_enabled: true }],
	});
	vi.mocked(getInstallationSettings).mockRejectedValue(
		new Error("Installation unavailable"),
	);
	const user = userEvent.setup();
	renderWithProviders(<ManagedConnections />);
	await user.click(await screen.findByRole("button", { name: /^App.*Home/ }));
	await user.click(
		screen.getByRole("button", { name: "Manage access for Team" }),
	);
	expect(
		screen.getByRole("menuitem", { name: "Webhook Settings" }),
	).toBeVisible();
	expect(screen.queryByText("Restore Webhook")).toBeNull();
	await user.click(
		screen.getByRole("menuitem", { name: "Manage on GitHub" }),
	);
	expect(getInstallationSettings).toHaveBeenCalledWith("source", "home");
	expect(await screen.findByRole("alert")).toHaveTextContent(
		"Installation unavailable",
	);
});

it("hides cached data during focus reconciliation and preserves confirmed loss", async () => {
	const fixture = await listGitHubConnections();
	const query = vi.mocked(listGitHubConnections);
	query.mockClear();
	query.mockResolvedValueOnce({
		...fixture,
		access: {
			source: { status: "unverified" },
		},
	});
	let complete!: (result: typeof fixture) => void;
	query.mockImplementationOnce(
		() =>
			new Promise((resolve) => {
				complete = resolve;
			}),
	);
	renderWithProviders(<ManagedConnections />);
	await screen.findByText("Access Unverified");
	fireEvent.focus(window);
	fireEvent(document, new Event("visibilitychange"));
	await screen.findByText("Checking GitHub access…");
	expect(screen.queryByText("App")).toBeNull();
	complete({
		...fixture,
		connections: [
			{
				...fixture.connections[0],
				repositories: [],
				solution_bindings: [
					{ id: "1", name: "Inventory", repository: "acme/private" },
				],
			},
		],
		access: {
			source: {
				status: "verified",
				selection: "selected",
				contents: "read",
			},
		},
	});
	await screen.findByText("Repository Access Lost");
	await userEvent.click(screen.getByRole("button", { name: /^App/ }));
	expect(screen.getByText("No Repositories")).toBeVisible();
	expect(query).toHaveBeenCalledTimes(2);
	expect(getInstallationSettings).not.toHaveBeenCalled();
});

it("picks up GitHub repository additions on focus without reauthorizing a saved App", async () => {
	const fixture = await listGitHubConnections();
	const source = fixture.connections[0];
	const query = vi.mocked(listGitHubConnections);
	const current = {
		...fixture,
		access: {
			source: {
				status: "verified" as const,
				selection: "selected" as const,
				contents: "read" as const,
			},
		},
	};
	query.mockResolvedValueOnce(current).mockResolvedValue({
		...current,
		connections: [
			{
				...source,
				solution_bindings: [
					{
						id: "catalog",
						name: "Inventory",
						repository: "acme/catalog",
					},
				],
				repositories: [
					...source.repositories,
					{
						...source.repositories[0],
						id: 3,
						full_name: "acme/catalog",
					},
				],
			},
		],
	});
	const user = userEvent.setup();
	renderWithProviders(<ManagedConnections />);
	await user.click(await screen.findByRole("button", { name: /^App/ }));
	expect(screen.getByText("1 Repository")).toBeVisible();
	fireEvent.focus(window);
	const trigger = await screen.findByRole("button", {
		name: "2 Repositories for Team",
	});
	expect(trigger).toHaveAttribute("aria-expanded", "false");
	trigger.focus();
	await user.keyboard("{Enter}");
	expect(trigger).toHaveAttribute("aria-expanded", "true");
	expect(
		screen.getByRole("list", { name: "Repositories for Team" }),
	).toBeVisible();
	expect(
		screen.getByRole("link", { name: "Inventory" }).closest("li"),
	).toHaveTextContent("acme/catalog");
	expect(screen.getAllByText(/acme\/catalog/)).toHaveLength(1);
	expect(screen.getByText("acme/catalog")).toBeVisible();
	expect(screen.getByText("acme/private")).toBeVisible();
	await user.keyboard("{Enter}");
	expect(
		screen.queryByRole("list", { name: "Repositories for Team" }),
	).toBeNull();
	expect(
		screen.getByRole("link", { name: "Inventory" }).closest("p"),
	).toHaveTextContent("acme/catalog");
	expect(reuseSolutionGitApp).not.toHaveBeenCalled();
	expect(authorizeGitApp).not.toHaveBeenCalled();
});

it("shows incomplete checks without requesting OAuth and confirms webhook repair separately", async () => {
	const user = userEvent.setup();
	const {
		connections: [source],
	} = await listGitHubConnections();
	vi.mocked(listGitHubConnections).mockResolvedValue({
		connections: [{ ...source, app_id: 77 }],
		access: { source: { status: "verified", contents: "read" } },
		installations: {
			"77": [
				{ id: 1, account: "Team" },
				{ id: 2, account: "Second" },
			],
		},
	});
	renderWithProviders(<ManagedConnections />);
	expect(await screen.findByText("Second")).toBeVisible();
	expect(screen.getByText("Access Unverified")).toBeVisible();
	expect(screen.queryByText("Authorize Accounts")).toBeNull();
	const group = screen.getByRole("button", { name: /^App/ });
	await user.click(group);
	expect(group).toHaveAttribute("aria-expanded", "false");
	expect(screen.queryByText(/Webhook signing needs repair/i)).toBeNull();
	const repair = screen.getByRole("button", { name: "Repair Webhook" });
	expect(repair).toHaveTextContent(/^$/);
	repair.focus();
	expect(await screen.findByRole("tooltip")).toHaveTextContent(
		"Repair Webhook",
	);
	await user.keyboard("{Enter}");
	expect(group).toHaveAttribute("aria-expanded", "false");
	expect(screen.getByRole("alertdialog")).toHaveTextContent(
		"replace the webhook secret",
	);
	expect(configureGitAppWebhook).not.toHaveBeenCalled();
	await user.click(screen.getByRole("button", { name: "Restore Signing" }));
	expect(configureGitAppWebhook).toHaveBeenCalledWith("source", "home", null);
	expect(reuseSolutionGitApp).not.toHaveBeenCalled();
	expect(authorizeGitApp).not.toHaveBeenCalled();
});

it("closes duplicate setup after GitHub returns", async () => {
	const {
		connections: [source],
	} = await listGitHubConnections();
	vi.mocked(listGitHubConnections).mockResolvedValue({
		connections: [{ ...source, app_id: 77 }],
		installations: {
			"77": [
				{ id: 1, account: "Team" },
				{ id: 2, account: "Other" },
			],
		},
	});
	function Returned() {
		const [open, setOpen] = useState(true);
		return (
			<GitHubConnections
				open={open}
				setOpen={setOpen}
				onClose={vi.fn()}
				callbackSetup={{
					app_id: 77,
					setup_id: "pending",
					purpose: "solution",
					source_organization_id: "home",
					stage: "repository",
					registration_saved: false,
					allow_workspace_write: false,
					expires_at: "2030-01-01",
					installations: [
						{ id: 1, account: "Team" },
						{ id: 2, account: "Other" },
					],
					repositories: [],
				}}
			/>
		);
	}
	renderWithProviders(<Returned />);
	expect(
		await screen.findByRole("button", { name: /2 Installations/ }),
	).toBeVisible();
	expect(screen.queryByText("Authorize Accounts")).toBeNull();
	expect(screen.queryByText("Setup")).toBeNull();
	expect(screen.queryByRole("switch")).toBeNull();
});

it("opens the managed App installation picker directly without creating another draft", async () => {
	const {
		connections: [source],
	} = await listGitHubConnections();
	vi.mocked(listGitHubConnections).mockResolvedValue({
		connections: [
			{ ...source, app_id: 77, installation_slug: "northwind-sync" },
		],
		access: { source: { status: "verified", contents: "read" } },
	});
	renderWithProviders(<ManagedConnections />);
	await userEvent.click(
		await screen.findByRole("button", { name: /Manage connection for/ }),
	);
	const add = await screen.findByRole("menuitem", {
		name: "Add Installation",
	});
	expect(add).toHaveAttribute(
		"href",
		"https://github.com/apps/northwind-sync/installations/new",
	);
	expect(add).toHaveAttribute("target", "_blank");
	expect(reuseSolutionGitApp).not.toHaveBeenCalled();
	expect(authorizeGitApp).not.toHaveBeenCalled();
});

it("keeps a revoked account distinct from the remaining verified installation", async () => {
	const {
		connections: [source],
	} = await listGitHubConnections();
	vi.mocked(listGitHubConnections).mockResolvedValue({
		connections: [
			{ ...source, app_id: 77, webhook_enabled: true },
			{
				...source,
				app_id: 77,
				webhook_enabled: true,
				id: "lost",
				installation_id: 2,
				name: "Old",
				repositories: [],
			},
		],
		installations: { "77": [{ id: 1, account: "Team" }] },
		access: {
			source: { status: "verified", contents: "write" },
			lost: { status: "revoked" },
		},
	});
	renderWithProviders(<ManagedConnections />);
	expect(await screen.findByText("1 Account Needs Attention")).toBeVisible();
	expect(screen.queryByText("Access Revoked")).toBeNull();
	await userEvent.click(
		screen.getByRole("button", { name: /1 Active Installation/ }),
	);
	expect(screen.getByText("Access Revoked")).toBeVisible();
	expect(screen.getByText("Solutions Only")).toBeVisible();
});

it("preserves the choice of an additional installation on a scoped callback", async () => {
	const {
		connections: [source],
	} = await listGitHubConnections();
	vi.mocked(listGitHubConnections).mockResolvedValue({
		connections: [{ ...source, app_id: 77 }],
		installations: {},
	});
	const setOpen = vi.fn();
	renderWithProviders(
		<GitHubConnections
			open
			setOpen={setOpen}
			onClose={vi.fn()}
			callbackSetup={{
				app_id: 77,
				setup_id: "customer",
				purpose: "solution",
				source_organization_id: "home",
				stage: "repository",
				registration_saved: false,
				allow_workspace_write: false,
				expires_at: "2030-01-01",
				installations: [
					{ id: 1, account: "Team" },
					{ id: 2, account: "Other" },
				],
				repositories: [],
			}}
		/>,
	);
	expect(await screen.findByText("Setup")).toBeVisible();
	expect(setOpen).not.toHaveBeenCalledWith(false);
	expect(authorizeGitApp).not.toHaveBeenCalled();
});
