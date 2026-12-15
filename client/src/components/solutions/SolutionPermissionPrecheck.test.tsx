import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SolutionPermissionFailure } from "./SolutionPermissionPrecheck";

describe("Solution permission failure", () => {
	it("shows the permission, the affected change, and the scope", () => {
		render(<SolutionPermissionFailure missing={[{
			id: "events@northwind",
			name: "Read and Write Events",
			scope: "Northwind IT",
			changes: [{ id: "subscription", description: "Subscribe Alert Triage to Workflow Retry Exhausted" }],
		}]} />);

		expect(screen.getByRole("alert")).toHaveTextContent("No changes were made.");
		const missing = screen.getByRole("list", { name: "Missing Permissions" });
		expect(within(missing).getByText("Read and Write Events")).toBeVisible();
		expect(within(missing).getByText("Northwind IT")).toBeVisible();
		expect(within(missing).getByText("Subscribe Alert Triage to Workflow Retry Exhausted")).toBeVisible();
		expect(screen.getByText("Ask someone who already has these permissions to install this Solution.")).toBeVisible();
	});
});
