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
			<WorkloadIdentitySettingsLink organizationId="org-1" />,
		);
		const link = screen.getByRole("link", {
			name: /Add Workload Identity/,
		});
		expect(link).toHaveAttribute(
			"href",
			"/settings/workload-identities?add=1&organization=org-1",
		);
		expect(link).toHaveAttribute("target", "_blank");
	});

	it("hides registration from ordinary connection editors", () => {
		canAt.mockImplementation(
			(permission: string) => permission === "settings.read",
		);
		renderWithProviders(<WorkloadIdentitySettingsLink />);
		expect(screen.queryByRole("link")).not.toBeInTheDocument();
	});
});
