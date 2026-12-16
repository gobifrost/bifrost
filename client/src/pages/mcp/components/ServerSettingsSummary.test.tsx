import { describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { ServerSettingsSummary } from "./ServerSettingsSummary";

vi.mock("@/lib/api-client", () => ({
	$api: {
		useMutation: () => ({ mutateAsync: vi.fn(), isPending: false }),
		useQuery: () => ({ data: [] }),
	},
}));

describe("ServerSettingsSummary", () => {
	it("edits the shared connection contract and shows the server logo uploader", () => {
		renderWithProviders(
			<ServerSettingsSummary
				server={{
					id: "server-1",
					name: "Calendar",
					server_url: "https://calendar.example.test/mcp",
					oauth_provider_id: null,
					redirect_url: null,
					discovery_metadata: null,
					organization_id: null,
					is_active: true,
					allow_personal_connections: true,
					connection_fields: [],
					created_at: "2026-12-13T00:00:00Z",
					updated_at: "2026-12-13T00:00:00Z",
				}}
			/>,
		);

		expect(screen.getByRole("heading", { name: "Connection Fields" })).toBeVisible();
		expect(
			screen.getByRole("group", { name: "Upload MCP server logo" }),
		).toBeVisible();
		expect(screen.getByText(/Refreshing tools imports icons/)).toBeVisible();
		expect(screen.getByLabelText("Allow Personal Connections")).toBeChecked();
	});
});
