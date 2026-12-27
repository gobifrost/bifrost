import { beforeEach, expect, it, vi } from "vitest";
import { renderWithProviders, screen, waitFor } from "@/test-utils";
import { NewConnectionDialog } from "./NewConnectionDialog";

const mocks = vi.hoisted(() => ({
	reload: vi.fn(),
	mutate: vi.fn(),
	authFetch: vi.fn(),
	orgError: true,
	organizations: [] as { id: string; name: string }[],
}));
vi.mock("@/hooks/useOrganizations", () => ({
	useOrganizations: () => ({
		data: mocks.organizations,
		isError: mocks.orgError,
		isLoading: false,
		isFetching: false,
		refetch: mocks.reload,
	}),
}));
vi.mock("@/lib/api-client", () => ({
	$api: {
		useMutation: () => ({ mutateAsync: mocks.mutate, isPending: false }),
	},
	authFetch: mocks.authFetch,
}));
beforeEach(() => {
	vi.clearAllMocks();
	mocks.orgError = true;
	mocks.organizations = [];
	mocks.mutate.mockResolvedValue({ id: "connection-1" });
	mocks.authFetch.mockImplementation(() =>
		Promise.resolve(
			Response.json([
				{
					id: "entra-attendance",
					name: "Teams Attendance",
					client_id: "client-123",
					token_endpoint: "https://login.example.test/token",
					scope: "https://graph.microsoft.com/.default",
				},
			]),
		),
	);
});

it("offers lookup recovery without allowing a connection with unavailable organizations", async () => {
	const { user } = renderWithProviders(
		<NewConnectionDialog open onOpenChange={vi.fn()} serverId="server" />,
	);
	expect(screen.getByRole("alert")).toHaveTextContent(
		"Could not load organizations.",
	);
	expect(
		screen.getByRole("combobox", { name: "Organization" }),
	).toBeDisabled();
	expect(screen.getByRole("button", { name: "Create" })).toBeDisabled();
	await user.type(screen.getByLabelText("Client ID"), "retained-client");
	await user.click(
		screen.getByRole("button", { name: "Retry organizations" }),
	);
	expect(mocks.reload).toHaveBeenCalledOnce();
	expect(screen.getByLabelText("Client ID")).toHaveValue("retained-client");
	expect(mocks.mutate).not.toHaveBeenCalled();
});

it("distinguishes a successful empty lookup from a failed lookup", () => {
	mocks.orgError = false;
	renderWithProviders(
		<NewConnectionDialog open onOpenChange={vi.fn()} serverId="server" />,
	);
	expect(
		screen.getByText("No organizations are available for this connection."),
	).toBeVisible();
	expect(screen.queryByRole("alert")).not.toBeInTheDocument();
	expect(screen.getByRole("button", { name: "Create" })).toBeDisabled();
});

it("uses Bifrost's public client metadata without requesting a secret when the server supports it", async () => {
	mocks.orgError = false;
	mocks.organizations = [{ id: "org-1", name: "Acme" }];
	const { user } = renderWithProviders(
		<NewConnectionDialog
			open
			onOpenChange={vi.fn()}
			serverId="server-1"
			allowPersonalConnections
			hasPersonalCatalog
			bifrostClientId="https://canonical.example/api/mcp/oauth/client-metadata.json"
		/>,
	);

	expect(screen.getByText(/People use the template sign-in/)).toBeVisible();
	await user.click(screen.getByRole("combobox", { name: "Organization" }));
	await user.click(screen.getByRole("option", { name: "Acme" }));
	expect(screen.queryByLabelText("Client Secret")).not.toBeInTheDocument();
	await user.click(screen.getByRole("button", { name: "Create" }));

	await waitFor(() => expect(mocks.mutate).toHaveBeenCalledOnce());
	expect(mocks.mutate).toHaveBeenCalledWith({
		body: expect.objectContaining({
			client_id:
				"https://canonical.example/api/mcp/oauth/client-metadata.json",
		}),
	});
	expect(mocks.mutate.mock.calls[0][0].body).not.toHaveProperty(
		"client_secret",
	);
});

it("uses a selected workload source instead of a browser-provided secret", async () => {
	mocks.orgError = false;
	mocks.organizations = [{ id: "org-1", name: "Acme" }];
	const { user } = renderWithProviders(
		<NewConnectionDialog
			open
			onOpenChange={vi.fn()}
			serverId="server-1"
			isClientCredentials
		/>,
	);

	await user.click(screen.getByRole("combobox", { name: "Organization" }));
	await user.click(screen.getByRole("option", { name: "Acme" }));
	await user.click(
		screen.getByRole("combobox", { name: "Client Authentication" }),
	);
	await user.click(screen.getByRole("option", { name: "Workload JWT" }));
	await waitFor(() => expect(mocks.authFetch).toHaveBeenCalledOnce());
	await user.click(screen.getByRole("combobox", { name: "Identity Source" }));
	await user.click(screen.getByRole("option", { name: "Teams Attendance" }));
	await user.click(screen.getByRole("button", { name: "Verify and Save" }));

	await waitFor(() => expect(mocks.mutate).toHaveBeenCalledOnce());
	expect(mocks.mutate).toHaveBeenCalledWith({
		body: expect.objectContaining({
			server_id: "server-1",
			organization_id: "org-1",
			client_id: "client-123",
			assertion_source_id: "entra-attendance",
		}),
	});
	expect(mocks.mutate.mock.calls[0][0].body).not.toHaveProperty(
		"client_secret",
	);
});

it("uses the endpoint override for workload identity eligibility and creation", async () => {
	mocks.orgError = false;
	mocks.organizations = [{ id: "org-1", name: "Acme" }];
	const { user } = renderWithProviders(
		<NewConnectionDialog
			open
			onOpenChange={vi.fn()}
			serverId="server-1"
			serverUrl="https://mcp.example.test/default"
			isClientCredentials
		/>,
	);

	await user.click(screen.getByRole("combobox", { name: "Organization" }));
	await user.click(screen.getByRole("option", { name: "Acme" }));
	await user.type(
		screen.getByLabelText("Server URL override"),
		"https://mcp.example.test/sovereign",
	);
	await user.click(
		screen.getByRole("combobox", { name: "Client Authentication" }),
	);
	await user.click(screen.getByRole("option", { name: "Workload JWT" }));

	await waitFor(() => expect(mocks.authFetch).toHaveBeenCalledOnce());
	expect(mocks.authFetch.mock.calls[0][0]).toContain(
		"server_url_override=https%3A%2F%2Fmcp.example.test%2Fsovereign",
	);
	await user.click(screen.getByRole("combobox", { name: "Identity Source" }));
	await user.click(screen.getByRole("option", { name: "Teams Attendance" }));
	await user.click(screen.getByRole("button", { name: "Verify and Save" }));

	await waitFor(() => expect(mocks.mutate).toHaveBeenCalledOnce());
	expect(mocks.mutate).toHaveBeenCalledWith({
		body: expect.objectContaining({
			server_url_override: "https://mcp.example.test/sovereign",
		}),
	});
});

it("clears a selected workload identity when its endpoint changes", async () => {
	mocks.orgError = false;
	mocks.organizations = [{ id: "org-1", name: "Acme" }];
	const { user } = renderWithProviders(
		<NewConnectionDialog
			open
			onOpenChange={vi.fn()}
			serverId="server-1"
			serverUrl="https://mcp.example.test/default"
			isClientCredentials
		/>,
	);

	await user.click(screen.getByRole("combobox", { name: "Organization" }));
	await user.click(screen.getByRole("option", { name: "Acme" }));
	await user.click(
		screen.getByRole("combobox", { name: "Client Authentication" }),
	);
	await user.click(screen.getByRole("option", { name: "Workload JWT" }));
	await waitFor(() => expect(mocks.authFetch).toHaveBeenCalledOnce());
	await user.click(screen.getByRole("combobox", { name: "Identity Source" }));
	await user.click(screen.getByRole("option", { name: "Teams Attendance" }));

	await user.type(
		screen.getByLabelText("Server URL override"),
		"https://mcp.example.test/sovereign",
	);
	await user.click(screen.getByRole("button", { name: "Verify and Save" }));

	expect(
		screen.getByText("Organization and identity source are required"),
	).toBeVisible();
	expect(mocks.mutate).not.toHaveBeenCalled();
});

vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({ canAt: () => false }),
}));

it("creates a registered public client without sending a stale secret", async () => {
	mocks.orgError = false;
	mocks.organizations = [{ id: "org-1", name: "Acme" }];
	const { user } = renderWithProviders(
		<NewConnectionDialog open onOpenChange={vi.fn()} serverId="server-1" />,
	);
	await user.click(screen.getByRole("combobox", { name: "Organization" }));
	await user.click(screen.getByRole("option", { name: "Acme" }));
	await user.type(screen.getByLabelText("Client ID"), "registered");
	await user.type(screen.getByLabelText("Client Secret"), "discard");
	await user.click(
		screen.getByRole("combobox", { name: "Token Endpoint Authentication" }),
	);
	await user.click(
		screen.getByRole("option", { name: "Public Client (PKCE)" }),
	);
	expect(screen.queryByLabelText("Client Secret")).not.toBeInTheDocument();
	await user.click(screen.getByRole("button", { name: "Create" }));
	await waitFor(() => expect(mocks.mutate).toHaveBeenCalledOnce());
	const { body } = mocks.mutate.mock.calls[0][0];
	expect(body).toMatchObject({
		client_id: "registered",
		token_endpoint_auth_method: "none",
	});
	expect(body).not.toHaveProperty("client_secret");
});

it("creates a private public client without requiring an organization", async () => {
	mocks.orgError = false;
	const { user } = renderWithProviders(
		<NewConnectionDialog
			open
			onOpenChange={vi.fn()}
			serverId="server-1"
			allowPersonalConnections
			isGlobalTemplate
		/>,
	);

	await user.click(
		screen.getByRole("radio", { name: "Personal Connections" }),
	);
	expect(screen.queryByLabelText("Organization")).not.toBeInTheDocument();
	expect(
		screen.getByText(/People can sign in without organization setup/i),
	).toBeVisible();
	await user.type(screen.getByLabelText("Client ID"), "registered");
	await user.click(
		screen.getByRole("combobox", {
			name: "Token Endpoint Authentication",
		}),
	);
	await user.click(
		screen.getByRole("option", { name: "Public Client (PKCE)" }),
	);
	await user.click(screen.getByRole("button", { name: "Create" }));

	await waitFor(() => expect(mocks.mutate).toHaveBeenCalledOnce());
	const { body } = mocks.mutate.mock.calls[0][0];
	expect(body).toMatchObject({
		server_id: "server-1",
		organization_id: null,
		client_id: "registered",
		token_endpoint_auth_method: "none",
	});
	expect(body).not.toHaveProperty("client_secret");
});
