import { beforeEach, describe, expect, it, vi } from "vitest";

import { renderWithProviders, screen, within } from "@/test-utils";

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

import { RoleRelationships } from "./RoleRelationships";

beforeEach(() => {
	state.include.mockReset().mockResolvedValue(undefined);
	state.exclude.mockReset().mockResolvedValue(undefined);
	state.refetch.mockReset();
});

describe("RoleRelationships", () => {
	it("shows both directions and discloses roles reached through nesting", async () => {
		const { user } = renderWithProviders(
			<RoleRelationships
				roleId="role-1"
				roleName="Help Desk"
				canManage
			/>,
		);

		const members = screen.getByRole("region", { name: "Roles" });
		expect(
			within(members).getByRole("link", { name: "Operations" }),
		).toHaveAttribute("href", "/roles/role-3/users");
		const memberOf = screen.getByRole("region", { name: "Member Of" });
		expect(within(memberOf).getByText("Support Access")).toBeVisible();
		expect(within(memberOf).getByText("Read Knowledge")).not.toBeVisible();
		await user.click(within(memberOf).getByText("Nested Roles (1)"));
		expect(within(memberOf).getByText("Read Knowledge")).toBeVisible();
	});

	it("adds a searched role after confirmation", async () => {
		const { user } = renderWithProviders(
			<RoleRelationships
				roleId="role-1"
				roleName="Help Desk"
				canManage
			/>,
		);

		await user.click(screen.getByRole("button", { name: "Add Role" }));
		const dialog = screen.getByRole("dialog", { name: "Add Role" });
		await user.type(
			within(dialog).getByRole("combobox", { name: "Search roles" }),
			"incident",
		);
		await user.click(
			within(dialog).getByRole("option", { name: "Incident Manager" }),
		);
		expect(state.include).not.toHaveBeenCalled();
		await user.click(
			within(dialog).getByRole("button", { name: "Add Role" }),
		);

		expect(state.include).toHaveBeenCalledWith({
			params: { path: { role_id: "role-1", included_role_id: "role-5" } },
		});
		expect(
			screen.queryByRole("dialog", { name: "Add Role" }),
		).not.toBeInTheDocument();
	});

	it("confirms before removing a direct role membership", async () => {
		const { user } = renderWithProviders(
			<RoleRelationships
				roleId="role-1"
				roleName="Help Desk"
				canManage
			/>,
		);

		await user.click(
			screen.getByRole("button", { name: "Remove Support Access" }),
		);
		const dialog = screen.getByRole("alertdialog", { name: "Remove Role" });
		await user.click(
			within(dialog).getByRole("button", { name: "Remove Role" }),
		);

		expect(state.exclude).toHaveBeenCalledWith({
			params: { path: { role_id: "role-1", included_role_id: "role-2" } },
		});
	});

	it("keeps a server refusal visible in the picker", async () => {
		state.include.mockRejectedValue({
			detail: "This inclusion would create a role cycle",
		});
		const { user } = renderWithProviders(
			<RoleRelationships
				roleId="role-1"
				roleName="Help Desk"
				canManage
			/>,
		);

		await user.click(screen.getByRole("button", { name: "Add Role" }));
		const dialog = screen.getByRole("dialog", { name: "Add Role" });
		await user.click(
			within(dialog).getByRole("option", { name: "Incident Manager" }),
		);
		await user.click(
			within(dialog).getByRole("button", { name: "Add Role" }),
		);

		expect(within(dialog).getByRole("alert")).toHaveTextContent(
			"This inclusion would create a role cycle",
		);
	});

	it("shows role relationships without mutation controls for non-admin viewers", () => {
		renderWithProviders(
			<RoleRelationships
				roleId="role-1"
				roleName="Help Desk"
				canManage={false}
			/>,
		);
		expect(screen.getByText("Support Access")).toBeVisible();
		expect(
			screen.queryByRole("button", { name: "Add Role" }),
		).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Remove Support Access" }),
		).not.toBeInTheDocument();
	});
});
