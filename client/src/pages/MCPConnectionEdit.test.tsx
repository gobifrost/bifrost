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
	available_to_autonomous: false,
	service_oauth_token_id: "token-1",
	created_at: "2026-01-01T00:00:00Z",
	updated_at: "2026-01-01T00:00:00Z",
	tools: [],
};
const server = {
	id: "server-1",
	name: "Attendance",
	server_url: "https://mcp.example.test",
	oauth_flow_type: "client_credentials",
};

const mocks = vi.hoisted(() => ({
	update: vi.fn(),
	authFetch: vi.fn(),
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
vi.mock("./mcp/components/ConnectionToolCatalog", () => ({
	ConnectionToolCatalog: () => null,
}));
vi.mock("@/lib/api-client", () => ({
	$api: {
		useQuery: (_method: string, path: string) => ({
			data: path.includes("mcp-servers") ? server : connection,
			isLoading: false,
			error: null,
			isFetching: false,
			refetch: vi.fn(),
		}),
		useMutation: () => ({
			mutateAsync: mocks.update,
			isPending: false,
			reset: vi.fn(),
		}),
	},
	apiClient: { PATCH: vi.fn(), POST: vi.fn() },
	authFetch: mocks.authFetch,
}));

beforeEach(() => {
	vi.clearAllMocks();
	mocks.update.mockResolvedValue({ ...connection });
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
