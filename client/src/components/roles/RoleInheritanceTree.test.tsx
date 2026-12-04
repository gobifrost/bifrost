import { describe, expect, it, vi } from "vitest";

import { renderWithProviders, screen } from "@/test-utils";

const role = (id: string, name: string) => ({
	id,
	name,
	description: null,
	is_builtin: false,
});

const inclusions: Record<string, unknown> = {
	"role-1": { includes: [role("role-2", "Support Access")] },
	"role-2": { includes: [role("role-3", "Read Knowledge")] },
	"role-3": { includes: [] },
	"role-9": { includes: [] },
};

vi.mock("@/hooks/useRoles", () => ({
	useRoleInclusions: (id: string) => ({
		data: inclusions[id],
		isLoading: false,
		isError: false,
	}),
}));

import { RoleInheritanceTree } from "./RoleInheritanceTree";

describe("RoleInheritanceTree", () => {
	it("expands inherited roles level by level", async () => {
		const { user } = renderWithProviders(
			<RoleInheritanceTree roleId="role-1" roleName="Help Desk" />,
		);
		expect(screen.getByText("Inherits From")).toBeVisible();
		expect(
			screen.getByRole("link", { name: "Support Access" }),
		).toHaveAttribute("href", "/roles/role-2/users");
		expect(screen.queryByText("Read Knowledge")).not.toBeInTheDocument();

		await user.click(
			screen.getByRole("button", { name: "Expand Support Access" }),
		);
		expect(screen.getByText("Read Knowledge")).toBeVisible();
		expect(screen.getByText("Via Support Access")).toBeInTheDocument();
	});

	it("renders nothing for a role that inherits from no roles", () => {
		const { container } = renderWithProviders(
			<RoleInheritanceTree roleId="role-9" roleName="Solo" />,
		);
		expect(container).toBeEmptyDOMElement();
	});
});
