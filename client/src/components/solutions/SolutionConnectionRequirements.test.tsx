import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { components } from "@/lib/v1";

import { SolutionConnectionRequirements } from "./SolutionConnectionRequirements";

describe("SolutionConnectionRequirements", () => {
	it("shows setup work separately from a personal field deferred until connection", () => {
		render(
			<SolutionConnectionRequirements
				requirements={[
					{
						name: "Calendar",
						kind: "integration",
						app_ids: ["app-1"],
						exists: true,
						template_matches: true,
						needs_admin_setup: false,
						fields: [
							{
								key: "tenant_id",
								label: "Tenant ID",
								managed: true,
								source: "mapping",
							},
							{
								key: "workspace_id",
								label: "Workspace ID",
								managed: false,
								source: "missing",
							},
						],
					},
				]}
			/>,
		);

		expect(
			screen.getByRole("heading", { name: "Connection Requirements" }),
		).toBeInTheDocument();
		expect(screen.getByText("Calendar")).toBeInTheDocument();
		expect(screen.getByText("Organization mapping")).toBeInTheDocument();
		expect(
			screen.getByText("Each person supplies this when they connect"),
		).toBeInTheDocument();
		expect(screen.getByText("Ready for Personal Connections")).toBeInTheDocument();
	});

	it("calls out missing local templates and conflicting declarations", () => {
		render(
			<SolutionConnectionRequirements
				requirements={[
					{
						name: "Calendar MCP",
						kind: "mcp_server",
						exists: false,
						template_matches: false,
						needs_admin_setup: true,
						template_issues: [
							"No local template",
							"Conflicting field: Tenant ID",
						],
					},
				]}
			/>,
		);

		expect(screen.getByText("MCP Server")).toBeInTheDocument();
		expect(screen.getByText("Needs Admin Setup")).toBeInTheDocument();
		expect(screen.getByText("No local template")).toBeInTheDocument();
		expect(
			screen.getByText("Conflicting field: Tenant ID"),
		).toBeInTheDocument();
	});

	it("shows the portable OAuth permissions requested by either connection kind", () => {
		const requirements: components["schemas"]["SolutionConnectionRequirementPreview"][] = [
			{
				name: "Personal Calendar",
				kind: "mcp_server",
				exists: true,
				template_matches: true,
				needs_admin_setup: false,
				requested_scopes: ["calendar.read", "calendar.events.read"],
			},
		];

		render(<SolutionConnectionRequirements requirements={requirements} />);

		expect(screen.getByText("Requested Permissions")).toBeInTheDocument();
		expect(screen.getByText("calendar.read")).toBeInTheDocument();
		expect(screen.getByText("calendar.events.read")).toBeInTheDocument();
	});
});
