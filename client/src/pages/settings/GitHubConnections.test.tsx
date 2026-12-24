import { beforeEach, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import { renderWithProviders, screen } from "@/test-utils";
import userEvent from "@testing-library/user-event";
import {
	listGitHubConnections,
	renameGitHubConnection,
	disconnectSolutionGitSource,
	removeSolutionGitSource,
	configureGitAppWebhook,
} from "@/services/githubGitApp";
import { GitHubConnections } from "./GitHubConnections";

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
vi.mock("@/services/githubGitApp", () => ({
	listGitHubConnections: vi.fn(),
	renameGitHubConnection: vi.fn(),
	disconnectSolutionGitSource: vi.fn(),
	removeSolutionGitSource: vi.fn(),
	reuseSolutionGitApp: vi.fn(),
	configureGitAppWebhook: vi.fn(),
}));

beforeEach(() => {
	vi.resetAllMocks();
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
	renderWithProviders(
		<GitHubConnections onClose={vi.fn()} open={false} setOpen={vi.fn()} />,
	);
	const user = userEvent.setup();
	await user.click(
		await screen.findByRole("button", { name: "Actions for Team" }),
	);
	await user.click(
		await screen.findByRole("menuitem", { name: "Disconnect" }),
	);
	expect(disconnectSolutionGitSource).toHaveBeenCalledWith("source", "home");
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
	await user.click(
		await screen.findByRole("button", { name: "Actions for Team" }),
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
	await user.click(
		await screen.findByRole("button", { name: "Actions for Team" }),
	);
	await user.click(
		await screen.findByRole("menuitem", { name: "Set Up Webhook" }),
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
	await user.click(screen.getByRole("button", { name: "Actions for Other" }));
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
	expect(await screen.findByText("Team")).toBeVisible();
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
