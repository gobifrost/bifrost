import { describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { renderWithProviders, screen } from "@/test-utils";
import { WorkloadIdentities } from "./WorkloadIdentities";

const { canAt, useQuery } = vi.hoisted(() => ({
	canAt: vi.fn(),
	useQuery: vi.fn(),
}));
vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({ canAt }),
}));
vi.mock("@/hooks/useOrganizations", () => ({
	useOrganizations: () => ({ data: [] }),
}));
vi.mock("@/lib/api-client", () => ({
	$api: { useQuery, useMutation: () => ({ isPending: false }) },
}));

describe("WorkloadIdentities", () => {
	it("preselects a single mounted JWT and prefills provider hints", () => {
		canAt.mockReturnValue(true);
		useQuery.mockImplementation((_, path) => ({
			isSuccess: true,
			data: path.endsWith("/discover")
				? [
						{
							file: "azure-token",
							issuer: "https://issuer.example.test",
							subject: "system:serviceaccount:bifrost:api",
							client_id_hint: "entra-client",
							token_endpoint_hint:
								"https://provider.example.test/token",
						},
					]
				: [],
		}));
		renderWithProviders(<WorkloadIdentities />, {
			initialEntries: ["/settings/workload-identities?add=1"],
		});
		expect(
			screen.getByRole("dialog", { name: "Add Workload Identity" }),
		).toBeVisible();
		expect(screen.getByLabelText("Mounted JWT")).toHaveTextContent(
			"azure-token",
		);
		expect(screen.getByLabelText("Client ID")).toHaveValue("entra-client");
		expect(screen.getByLabelText("Token Endpoint")).toHaveValue(
			"https://provider.example.test/token",
		);
	});

	it("shows the mount prerequisite when discovery has no candidates", () => {
		canAt.mockReturnValue(true);
		useQuery.mockReturnValue({ data: [], isSuccess: true });
		renderWithProviders(<WorkloadIdentities />, {
			initialEntries: ["/settings/workload-identities?add=1"],
		});
		expect(screen.getByText(/No JWTs found/)).toBeVisible();
		expect(
			screen.getByRole("button", { name: "Check Again" }),
		).toBeVisible();
	});

	it("locks the originating use while prefilling provider and MCP values", () => {
		canAt.mockReturnValue(true);
		useQuery.mockImplementation((_, path) => ({
			isSuccess: true,
			data: path.endsWith("/discover")
				? [
						{
							file: "azure-token",
							issuer: null,
							subject: null,
							client_id_hint: "entra-client",
							token_endpoint_hint: null,
							audience: "api://Bifrost",
						},
					]
				: [],
		}));
		renderWithProviders(<WorkloadIdentities />, {
			initialEntries: [
				"/settings/workload-identities?add=1&kind=mcp&organization=org-1&resourceUrl=https%3A%2F%2Fmcp.example.test&tokenEndpoint=https%3A%2F%2Fprovider.example.test%2Ftoken&scope=mcp.read",
			],
		});

		expect(screen.getByLabelText("Allowed Use")).toHaveValue(
			"MCP for an Organization",
		);
		expect(screen.getByLabelText("MCP Endpoint")).toHaveValue(
			"https://mcp.example.test",
		);
		expect(screen.getByLabelText("MCP Endpoint")).toHaveAttribute(
			"readonly",
		);
		expect(screen.getByLabelText("Token Endpoint")).toHaveValue(
			"https://provider.example.test/token",
		);
		expect(screen.getByLabelText("Token Endpoint")).toHaveAttribute(
			"readonly",
		);
		expect(screen.getByLabelText("Scopes")).toHaveValue("mcp.read");
		expect(screen.getByLabelText("Scopes")).toHaveAttribute("readonly");
	});

	it("shows saved identity details and lifecycle actions", async () => {
		canAt.mockReturnValue(true);
		useQuery.mockImplementation((_, path) => ({
			data: path.endsWith("/discover")
				? []
				: [
						{
							id: "source-identity-1",
							name: "MCP automation",
							file: "/var/run/secrets/tokens/mcp",
							client_id: "client-123",
							token_endpoint: "https://issuer.example.test/token",
							scope: "mcp.read mcp.write",
							resource_url: "https://mcp.example.test",
							allowed_targets: [
								{
									kind: "mcp",
									organization_id: "org-1",
								},
							],
							dependencies: {
								integration_connections: 0,
								mcp_connections: 1,
								links: [
									{
										kind: "mcp",
										id: "connection-1",
										name: "Production MCP",
										href: "/mcp-servers/server-1/connections/connection-1/edit",
									},
								],
							},
						},
					],
		}));

		renderWithProviders(<WorkloadIdentities />);
		await userEvent.setup().click(screen.getByRole("button", { name: "Details" }));

		expect(screen.getByText("/var/run/secrets/tokens/mcp")).toBeVisible();
		expect(screen.getByText("client-123")).toBeVisible();
		expect(screen.getByText("mcp.read mcp.write")).toBeVisible();
		expect(screen.getByText("source-identity-1")).toBeVisible();
		expect(
			screen.getByRole("button", { name: "Edit MCP automation" }),
		).toBeVisible();
		expect(
			screen.getByRole("button", { name: "Remove MCP automation" }),
		).toBeVisible();
		expect(
			screen.getByRole("link", { name: "Production MCP" }),
		).toBeVisible();
		expect(
			screen.getByRole("link", { name: "Production MCP" }),
		).toHaveAttribute(
			"href",
			"/mcp-servers/server-1/connections/connection-1/edit",
		);
	});
});
