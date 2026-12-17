import { expect, it, vi } from "vitest";
import { renderWithProviders, screen, within } from "@/test-utils";
import { AgentMCPConnectionsPanel } from "./AgentMCPConnectionsPanel";

vi.mock("@/lib/api-client", async (importOriginal) => ({
	...(await importOriginal<typeof import("@/lib/api-client")>()),
	$api: {
		useQuery: (_method: string, path: string) => ({
			data:
				path === "/api/mcp-servers"
					? [{ id: "server", name: "Calendar" }]
					: [
							{
								id: "direct",
								organization_id: null,
								server_id: "server",
							},
							{
								id: "local",
								organization_id: "org",
								server_id: "server",
							},
							{
								id: "other",
								organization_id: "other",
								server_id: "server",
							},
						],
		}),
		queryOptions: (_method: string, _path: string, params: unknown) => ({
			queryKey: ["connection", params],
			queryFn: async () => ({ tools: [] }),
		}),
	},
}));

it("distinguishes personal and organization grants on the same template", () => {
	const props = { value: [], onChange: vi.fn() };
	const { rerender } = renderWithProviders(
		<AgentMCPConnectionsPanel {...props} organizationId="org" />,
	);
	const row = (id: string) =>
		screen.getByTestId("agent-mcp-connection-row-" + id);
	expect(within(row("direct")).getByText("Personal")).toBeVisible();
	expect(within(row("local")).getByText("Organization")).toBeVisible();
	expect(screen.getAllByRole("checkbox")).toHaveLength(2);
	rerender(<AgentMCPConnectionsPanel {...props} organizationId={null} />);
	expect(within(row("direct")).getByRole("checkbox")).toBeVisible();
	expect(screen.getAllByRole("checkbox")).toHaveLength(1);
});
