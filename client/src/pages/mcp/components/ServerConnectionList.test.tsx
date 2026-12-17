import { expect, it } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { ServerConnectionList } from "./ServerConnectionList";

it("labels a template-level personal catalog without an organization owner", () => {
	renderWithProviders(
		<ServerConnectionList
			serverId="server-1"
			allowPersonalConnections
			organizationNames={new Map([["org-1", "Acme"]])}
			connections={[
				{
					id: "personal-1",
					organization_id: null,
					service_oauth_token_id: null,
					use_personal_connections: true,
					available_in_chat: false,
					available_to_autonomous: false,
					tools: [],
				},
			]}
		/>,
	);

	expect(screen.getByText("Personal Connections")).toBeVisible();
	expect(screen.getByText("Individual Sign-In")).toBeVisible();
	expect(screen.getByText("None Cached")).toBeVisible();
	expect(screen.getByText("Personal Account")).toBeVisible();
	expect(screen.getByText("Unavailable")).toBeVisible();
	expect(screen.queryByText("Acme")).not.toBeInTheDocument();
	expect(
		screen.getByRole("link", { name: "View Personal Connections" }),
	).toBeVisible();
});

it.each([true, false])(
	"reports the effective Chat account when the template permits personal sign-in: %s",
	(allowed) => {
		renderWithProviders(
			<ServerConnectionList
				serverId="server-1"
				allowPersonalConnections={allowed}
				organizationNames={new Map([["org-1", "Acme"]])}
				connections={[
					{
						id: "connection-1",
						organization_id: "org-1",
						service_oauth_token_id: null,
						use_personal_connections: true,
						available_in_chat: false,
						available_to_autonomous: false,
					},
				]}
			/>,
		);

		expect(
			screen.getByText(
				allowed ? "Individual Sign-In" : "No Service Connection",
			),
		).toBeVisible();
		expect(screen.getAllByText("Unavailable")).toHaveLength(
			allowed ? 1 : 2,
		);
		expect(screen.queryByText("Personal Account") !== null).toBe(allowed);
		expect(
			screen.getByRole("link", { name: "Manage Acme connection" }),
		).toHaveAttribute(
			"href",
			"/mcp-servers/server-1/connections/connection-1/edit",
		);
	},
);
