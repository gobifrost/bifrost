import { beforeEach, expect, it, vi } from "vitest";
import { renderWithProviders, screen, waitFor } from "@/test-utils";
import { AssertionSourceSelector } from "./AssertionSourceSelector";

const mocks = vi.hoisted(() => ({
	authFetch: vi.fn(),
	change: vi.fn(),
}));

vi.mock("@/lib/api-client", () => ({ authFetch: mocks.authFetch }));

const source = {
	id: "entra-attendance",
	name: "Teams Attendance",
	client_id: "client-123",
	token_endpoint: "https://login.example.test/token",
	scope: "https://graph.microsoft.com/.default",
};

beforeEach(() => {
	vi.clearAllMocks();
	mocks.authFetch.mockResolvedValue(Response.json([source]));
});

it("loads scoped sources and returns the selected source", async () => {
	const { user } = renderWithProviders(
		<AssertionSourceSelector
			mcpServerId="server-1"
			organizationId="org-1"
			value={null}
			onValueChange={mocks.change}
		/>,
	);

	await waitFor(() => expect(mocks.authFetch).toHaveBeenCalledOnce());
	expect(mocks.authFetch.mock.calls[0][0]).toContain(
		"mcp_server_id=server-1",
	);
	expect(mocks.authFetch.mock.calls[0][0]).toContain("organization_id=org-1");

	await user.click(screen.getByRole("combobox", { name: "Identity Source" }));
	await user.click(screen.getByRole("option", { name: source.name }));
	expect(mocks.change).toHaveBeenCalledWith(source);
});

it("explains when the deployment no longer provides a saved source", async () => {
	mocks.authFetch.mockResolvedValue(Response.json([]));
	renderWithProviders(
		<AssertionSourceSelector
			mcpServerId="server-1"
			organizationId="org-1"
			value="removed-source"
			onValueChange={mocks.change}
		/>,
	);

	await waitFor(() =>
		expect(screen.getByText("Identity Source Unavailable")).toBeVisible(),
	);
	expect(
		screen.getByText(
			"No workload identities are available for this connection.",
		),
	).toBeVisible();
});

it("keeps the selected value available for correction when loading fails", async () => {
	mocks.authFetch.mockResolvedValue(
		new Response(JSON.stringify({ detail: "Source service unavailable" }), {
			status: 503,
			headers: { "Content-Type": "application/json" },
		}),
	);
	const { user } = renderWithProviders(
		<AssertionSourceSelector
			mcpServerId="server-1"
			organizationId="org-1"
			value="entra-attendance"
			onValueChange={mocks.change}
		/>,
	);

	await waitFor(() =>
		expect(screen.getByText("Source service unavailable")).toBeVisible(),
	);
	await user.click(
		screen.getByRole("button", { name: "Retry identity sources" }),
	);
	await waitFor(() => expect(mocks.authFetch).toHaveBeenCalledTimes(2));
	expect(mocks.change).not.toHaveBeenCalled();
});

it("explains when the server's audience prevents workload JWT authentication", () => {
	renderWithProviders(
		<AssertionSourceSelector
			mcpServerId="server-1"
			serverUrl="https://mcp.example.test"
			organizationId="org-1"
			value={null}
			onValueChange={mocks.change}
			workloadIdentityIncompatibility="This server uses an OAuth audience that Workload JWT does not support."
		/>,
	);

	expect(
		screen.getByText(
			"This server uses an OAuth audience that Workload JWT does not support.",
		),
	).toBeVisible();
	expect(mocks.authFetch).not.toHaveBeenCalled();
});


vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({ canAt: () => false }),
}));
