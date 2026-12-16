import { beforeEach, expect, it, vi } from "vitest";
import { renderWithProviders, screen, waitFor } from "@/test-utils";
import { MCPConnectionEdit } from "./MCPConnectionEdit";

const connection = {
	id: "connection-1",
	server_id: "server-1",
	organization_id: "org-1",
	client_id: "client-123",
	assertion_source_id: "entra-attendance",
	server_url_override: null,
	available_in_chat: false,
	use_personal_connections: true,
	available_to_autonomous: false,
	service_oauth_token_id: "token-1" as string | null,
	credentials_configured: true as boolean | null,
	service_oauth_status: null as string | null,
	service_oauth_refresh_error: null as string | null,
	service_oauth_last_refresh_attempt: null as string | null,
	created_at: "2026-01-01T00:00:00Z",
	updated_at: "2026-01-01T00:00:00Z",
	tools: [] as {
		id: string;
		tool_name: string;
		enabled: boolean;
		disabled_reason?: string;
	}[],
};
const server = {
	id: "server-1",
	name: "Attendance",
	allow_personal_connections: false,
	server_url: "https://mcp.example.test",
	oauth_flow_type: "client_credentials",
	public_client_id: null as string | null,
};
const personalConnection = {
	connection_id: "connection-1",
	organization_id: null,
	organization_name: null,
	connection_name: "Attendance",
	logo_url: null,
	status: "not_connected" as const,
	fields: [],
};

const mocks = vi.hoisted(() => ({
	update: vi.fn(),
	authFetch: vi.fn(),
	post: vi.fn(),
	refetchConnection: vi.fn(),
}));

vi.mock("@/contexts/AuthContext", () => ({
	useAuth: () => ({ user: { email: "admin@example.test" } }),
}));
vi.mock("@/hooks/useOrganizations", () => ({
	useOrganizations: () => ({ data: [{ id: "org-1", name: "Acme" }] }),
}));
vi.mock("@/hooks/useOrganizationName", () => ({
	useOrganizationName: () => () => "Acme",
}));
vi.mock("@/lib/api-client", () => ({
	$api: {
		useQuery: (_method: string, path: string) => ({
			data:
				path === "/api/integrations/personal-connections"
					? []
					: path === "/api/me/mcp-connections/available"
						? [personalConnection]
						: path.includes("mcp-servers")
							? server
							: connection,
			isLoading: false,
			error: null,
			isFetching: false,
			refetch: mocks.refetchConnection,
		}),
		useMutation: () => ({
			mutateAsync: mocks.update,
			isPending: false,
			reset: vi.fn(),
		}),
	},
	apiClient: { PATCH: vi.fn(), POST: mocks.post },
	authFetch: mocks.authFetch,
}));

beforeEach(() => {
	vi.clearAllMocks();
	server.oauth_flow_type = "client_credentials";
	server.allow_personal_connections = false;
	server.public_client_id = null;
	connection.organization_id = "org-1";
	connection.tools = [];
	connection.use_personal_connections = true;
	connection.available_in_chat = false;
	connection.service_oauth_token_id = "token-1";
	connection.service_oauth_status = null;
	connection.service_oauth_refresh_error = null;
	connection.service_oauth_last_refresh_attempt = null;
	connection.credentials_configured = true;
	mocks.update.mockResolvedValue({ ...connection });
	mocks.post.mockResolvedValue({
		data: undefined,
		error: { detail: "Token rejected" },
	});
	mocks.authFetch.mockResolvedValue(
		Response.json([
			{
				id: "entra-attendance",
				name: "Teams Attendance",
				client_id: "client-123",
				token_endpoint: "https://login.example.test/token",
				scope: "https://graph.microsoft.com/.default",
			},
		]),
	);
});

it("requires setup after disconnecting a workload-bound connection", async () => {
	connection.service_oauth_token_id = null;
	connection.service_oauth_status = "disconnected";
	connection.credentials_configured = false;
	renderWithProviders(<MCPConnectionEdit />, {
		initialEntries: ["/mcp-servers/server-1/connections/connection-1/edit"],
	});

	await waitFor(() =>
		expect(screen.getByText("Disconnected — setup required")).toBeVisible(),
	);
	expect(
		screen.getByText(
			/credentials for the previous service token were cleared/i,
		),
	).toBeVisible();
	expect(
		screen.queryByRole("button", { name: "Connect" }),
	).not.toBeInTheDocument();
	expect(
		screen.queryByRole("button", { name: "Test Workload JWT" }),
	).not.toBeInTheDocument();
});

it("refreshes saved diagnostics after a workload verification failure", async () => {
	const { user } = renderWithProviders(<MCPConnectionEdit />, {
		initialEntries: ["/mcp-servers/server-1/connections/connection-1/edit"],
	});

	await waitFor(() =>
		expect(
			screen.getByRole("button", { name: "Test Workload JWT" }),
		).toBeVisible(),
	);
	await user.click(screen.getByRole("button", { name: "Test Workload JWT" }));

	await waitFor(() => expect(mocks.refetchConnection).toHaveBeenCalled());
});

it("shows a persisted renewal failure and offers reconnect as the recovery", async () => {
	server.oauth_flow_type = "authorization_code";
	connection.service_oauth_status = "refresh_failed";
	connection.service_oauth_refresh_error =
		"The vendor rejected the refresh token.";
	connection.service_oauth_last_refresh_attempt = "2026-12-06T12:30:00Z";
	const { user } = renderWithProviders(<MCPConnectionEdit />, {
		initialEntries: ["/mcp-servers/server-1/connections/connection-1/edit"],
	});

	await waitFor(() =>
		expect(screen.getByText("Token renewal needs attention")).toBeVisible(),
	);
	expect(
		screen.getByText("The vendor rejected the refresh token."),
	).toBeVisible();
	expect(screen.getByText(/Last renewal attempt:/)).toBeVisible();
	await user.click(screen.getByRole("button", { name: "Retry connection" }));
	expect(
		screen.getByRole("dialog", { name: "Connect Attendance" }),
	).toBeVisible();
});

it("explicitly clears the workload binding when switching back to a client secret", async () => {
	const { user } = renderWithProviders(<MCPConnectionEdit />, {
		initialEntries: ["/mcp-servers/server-1/connections/connection-1/edit"],
	});

	await waitFor(() =>
		expect(
			screen.getByRole("combobox", { name: "Client Authentication" }),
		).toHaveTextContent("Workload JWT"),
	);
	await user.click(
		screen.getByRole("combobox", { name: "Client Authentication" }),
	);
	await user.click(screen.getByRole("option", { name: "Client Secret" }));
	await user.type(screen.getByLabelText("New client secret"), "next-secret");
	await user.click(screen.getByRole("button", { name: "Save" }));

	await waitFor(() => expect(mocks.update).toHaveBeenCalledOnce());
	expect(mocks.update).toHaveBeenCalledWith({
		params: { path: { connection_id: "connection-1" } },
		body: expect.objectContaining({
			assertion_source_id: null,
			client_secret: "next-secret",
		}),
	});
});

it("keeps the migrated shared Chat choice visible until the administrator selects personal accounts", async () => {
	server.oauth_flow_type = "authorization_code";
	server.allow_personal_connections = true;
	connection.use_personal_connections = false;
	connection.available_in_chat = true;
	const { user } = renderWithProviders(<MCPConnectionEdit />, {
		initialEntries: ["/mcp-servers/server-1/connections/connection-1/edit"],
	});
	const personal = await screen.findByRole("switch", {
		name: /Use Personal Accounts/,
	});
	await waitFor(() => expect(personal).not.toBeChecked());
	expect(
		screen.getByRole("switch", { name: "Available in User Chat" }),
	).toBeChecked();
	await user.click(personal);
	expect(screen.getByText(/Chat uses each person/)).toBeVisible();
	expect(
		screen.queryByRole("switch", { name: "Available in User Chat" }),
	).not.toBeInTheDocument();
});

it("drops a pending approval when refreshing a changed input contract", async () => {
	connection.tools = [
		{
			id: "one",
			tool_name: "Read appointments",
			enabled: false,
			disabled_reason: "Admin approval required",
		},
	];
	const { user } = renderWithProviders(<MCPConnectionEdit />, {
		initialEntries: ["/mcp-servers/server-1/connections/connection-1/edit"],
	});
	await waitFor(() =>
		expect(
			screen.getByRole("combobox", { name: "Client Authentication" }),
		).toHaveTextContent("Workload JWT"),
	);
	const tool = screen.getByRole("checkbox", { name: /Read appointments/ });
	await user.click(tool);
	expect(tool).toBeChecked();
	mocks.update.mockResolvedValueOnce({ enabled: 0, total: 1 });
	await user.click(screen.getByRole("button", { name: "Refresh catalog" }));
	await waitFor(() => expect(tool).not.toBeChecked());
});

it("keeps a template-managed personal catalog free of organization service controls", async () => {
	server.oauth_flow_type = "authorization_code";
	server.allow_personal_connections = true;
	server.public_client_id = "client-123";
	connection.organization_id = null as unknown as string;
	connection.service_oauth_token_id = null;
	renderWithProviders(<MCPConnectionEdit />, {
		initialEntries: ["/mcp-servers/server-1/connections/connection-1/edit"],
	});

	await waitFor(() =>
		expect(
			screen.getByRole("heading", { name: "Personal Connections" }),
		).toBeVisible(),
	);
	expect(screen.getByText("Bifrost Client Identity")).toBeVisible();
	expect(
		screen.queryByText("Optional URL overrides"),
	).not.toBeInTheDocument();
	expect(screen.queryByText("Availability")).not.toBeInTheDocument();
	expect(
		screen.queryByText("Shared service connection"),
	).not.toBeInTheDocument();
	expect(
		screen.queryByRole("button", { name: "Delete connection" }),
	).not.toBeInTheDocument();
});

it("allows a manually configured personal client to be edited or removed", async () => {
	server.oauth_flow_type = "authorization_code";
	server.allow_personal_connections = true;
	connection.organization_id = null as unknown as string;
	connection.service_oauth_token_id = null;
	renderWithProviders(<MCPConnectionEdit />, {
		initialEntries: ["/mcp-servers/server-1/connections/connection-1/edit"],
	});

	await waitFor(() =>
		expect(screen.getByLabelText("Client ID")).toBeVisible(),
	);
	expect(
		screen.getByRole("button", { name: "Delete connection" }),
	).toBeVisible();
	expect(
		screen.queryByText("Optional URL overrides"),
	).not.toBeInTheDocument();
	expect(
		screen.queryByText("Shared service connection"),
	).not.toBeInTheDocument();
});
