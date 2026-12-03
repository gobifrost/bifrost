import { beforeEach, describe, expect, it, vi } from "vitest";

import { renderWithProviders, screen } from "@/test-utils";

const state = vi.hoisted(() => ({
	inclusions: {
		role_id: "role-1",
		includes: [
			{
				id: "role-2",
				name: "Support Access",
				description: "Support permissions",
				is_builtin: false,
			},
		],
		included_by: [
			{
				id: "role-3",
				name: "Operations",
				description: null,
				is_builtin: false,
			},
		],
		effective_roles: [
			{
				id: "role-2",
				name: "Support Access",
				description: "Support permissions",
				is_builtin: false,
			},
			{
				id: "role-4",
				name: "Read Knowledge",
				description: null,
				is_builtin: false,
			},
		],
	},
	roles: [
		{
			id: "role-2",
			name: "Support Access",
			description: "Support permissions",
			is_builtin: false,
		},
		{
			id: "role-5",
			name: "Incident Manager",
			description: "Coordinates incidents",
			is_builtin: false,
		},
	],
	include: vi.fn(),
	exclude: vi.fn(),
	refetch: vi.fn(),
}));

vi.mock("@/hooks/useRoles", () => ({
	useRoleInclusions: () => ({
		data: state.inclusions,
		isError: false,
		isLoading: false,
		isFetching: false,
		refetch: state.refetch,
	}),
	useRoles: () => ({
		data: state.roles,
		isError: false,
		isLoading: false,
		isFetching: false,
		refetch: state.refetch,
	}),
	useIncludeRole: () => ({ mutateAsync: state.include, isPending: false }),
	useExcludeRole: () => ({ mutateAsync: state.exclude, isPending: false }),
}));

import { RoleInclusionsPanel, RoleMemberRoles } from "./RoleInclusionsPanel";

beforeEach(() => {
	state.include.mockReset().mockResolvedValue(undefined);
	state.exclude.mockReset().mockResolvedValue(undefined);
	state.refetch.mockReset();
});

describe("RoleInclusionsPanel", () => {
	it("shows roles this role inherits directly or through another role", () => {
		renderWithProviders(
			<RoleInclusionsPanel
				roleId="role-1"
				roleName="Help Desk"
				canManage
			/>,
		);

		expect(
			screen.getByRole("heading", { name: "Includes" }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("heading", { name: "Effective Roles" }),
		).toBeInTheDocument();
		expect(screen.getAllByText("Support Access")).toHaveLength(2);
		expect(screen.queryByText("Operations")).not.toBeInTheDocument();
		expect(screen.getByText("Read Knowledge")).toBeInTheDocument();
	});

	it("includes the selected custom role through the inclusion mutation", async () => {
		const { user } = renderWithProviders(
			<RoleInclusionsPanel
				roleId="role-1"
				roleName="Help Desk"
				canManage
			/>,
		);

		await user.click(
			screen.getByRole("combobox", { name: "Role to Include" }),
		);
		await user.click(screen.getByText("Incident Manager"));
		await user.click(screen.getByRole("button", { name: "Include Role" }));

		expect(state.include).toHaveBeenCalledWith({
			params: {
				path: { role_id: "role-1", included_role_id: "role-5" },
			},
		});
	});

	it("confirms before removing a direct inclusion", async () => {
		const { user } = renderWithProviders(
			<RoleInclusionsPanel
				roleId="role-1"
				roleName="Help Desk"
				canManage
			/>,
		);

		await user.click(
			screen.getByRole("button", { name: "Remove Support Access" }),
		);
		expect(
			screen.getByRole("heading", { name: "Remove Role Inclusion" }),
		).toBeInTheDocument();
		await user.click(
			screen.getByRole("button", { name: "Remove Inclusion" }),
		);

		expect(state.exclude).toHaveBeenCalledWith({
			params: {
				path: { role_id: "role-1", included_role_id: "role-2" },
			},
		});
	});

	it("keeps a server refusal visible so the administrator can recover", async () => {
		state.include.mockRejectedValue({
			detail: "This inclusion would create a role cycle",
		});
		const { user } = renderWithProviders(
			<RoleInclusionsPanel
				roleId="role-1"
				roleName="Help Desk"
				canManage
			/>,
		);

		await user.click(
			screen.getByRole("combobox", { name: "Role to Include" }),
		);
		await user.click(screen.getByText("Incident Manager"));
		await user.click(screen.getByRole("button", { name: "Include Role" }));

		expect(
			await screen.findByText("This inclusion would create a role cycle"),
		).toBeVisible();
	});

	it("keeps inclusion controls read-only for non-admin viewers", () => {
		renderWithProviders(
			<RoleInclusionsPanel
				roleId="role-1"
				roleName="Help Desk"
				canManage={false}
			/>,
		);

		expect(
			screen.getByText(
				"Only Platform Admins can change role inclusions.",
			),
		).toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Include Role" }),
		).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Remove Support Access" }),
		).not.toBeInTheDocument();
	});
});

describe("RoleMemberRoles", () => {
	it("lists roles that directly inherit access from the current role", () => {
		renderWithProviders(<RoleMemberRoles roleId="role-1" />);

		expect(screen.getByRole("link", { name: "Operations" })).toHaveAttribute(
			"href",
			"/roles/role-3/inclusions",
		);
		expect(screen.queryByText("Support Access")).not.toBeInTheDocument();
	});
});
