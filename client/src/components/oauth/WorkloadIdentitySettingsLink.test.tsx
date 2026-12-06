import { describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { WorkloadIdentitySettingsLink } from "./WorkloadIdentitySettingsLink";

const { canAt } = vi.hoisted(() => ({ canAt: vi.fn() }));
vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({ canAt }),
}));

describe("WorkloadIdentitySettingsLink", () => {
	it("opens the add form in a new tab with the MCP organization selected", () => {
		canAt.mockReturnValue(true);
		renderWithProviders(
			<WorkloadIdentitySettingsLink
				allowedUse={{ kind: "mcp", organizationId: "org-1" }}
			/>,
		);
		const link = screen.getByRole("link", {
			name: /Add Workload Identity/,
		});
		expect(link).toHaveAttribute(
			"href",
			"/settings/workload-identities?add=1&kind=mcp&organization=org-1",
		);
		expect(link).toHaveAttribute("target", "_blank");
	});

	it("locks a quick add to its originating connection and provider values", () => {
		canAt.mockReturnValue(true);
		renderWithProviders(
			<WorkloadIdentitySettingsLink
				allowedUse={{
					kind: "mcp",
					organizationId: "org-1",
					resourceUrl: "https://mcp.example.test",
				}}
				tokenEndpoint="https://provider.example.test/token"
				scope=""
			/>,
		);

		expect(screen.getByRole("link", { name: /Add Workload Identity/ })).toHaveAttribute(
			"href",
			"/settings/workload-identities?add=1&kind=mcp&organization=org-1&resourceUrl=https%3A%2F%2Fmcp.example.test&tokenEndpoint=https%3A%2F%2Fprovider.example.test%2Ftoken&scope=",
		);
	});

	it("hides registration from ordinary connection editors", () => {
		canAt.mockImplementation(
			(permission: string) => permission === "settings.read",
		);
		renderWithProviders(<WorkloadIdentitySettingsLink />);
		expect(screen.queryByRole("link")).not.toBeInTheDocument();
	});
});
