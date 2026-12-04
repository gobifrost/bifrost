import { beforeEach, describe, expect, it, vi } from "vitest";

import { renderWithProviders, screen, within } from "@/test-utils";

const role = (id: string, name: string, description: string | null = null) => ({
	id,
	name,
	description,
	is_builtin: false,
});

const state = vi.hoisted(() => ({
	inclusions: {} as Record<string, unknown>,
	users: {} as Record<string, unknown>,
	roles: [] as unknown[],
	include: vi.fn(),
	exclude: vi.fn(),
	assign: vi.fn(),
	unassign: vi.fn(),
}));

const query = (data: unknown) => ({
	data,
	isError: false,
	isLoading: false,
	isFetching: false,
	refetch: vi.fn(),
});

vi.mock("@/hooks/useRoles", () => ({
	useRoleInclusions: (id: string) => query(state.inclusions[id]),
	useRoleUsersPage: (id: string | undefined) =>
		query(id ? (state.users[id] ?? { users: [], total: 0 }) : undefined),
	useRoles: () => query(state.roles),
	useRoleUserIds: () => query(new Set(["user-1"])),
	useIncludeRole: () => ({ mutateAsync: state.include, isPending: false }),
	useExcludeRole: () => ({ mutateAsync: state.exclude, isPending: false }),
	useAssignUsersToRole: () => ({
		mutateAsync: state.assign,
		isPending: false,
	}),
	useBulkUnassignUsers: () => ({
		mutateAsync: state.unassign,
		isPending: false,
	}),
}));
vi.mock("@/hooks/useUsers", () => ({
	useUsersFiltered: () =>
		query([
			{ id: "user-9", name: "Casey Lee", email: "casey@example.com" },
		]),
}));
vi.mock("@/hooks/useOrganizations", () => ({
	useOrgLookup: () => () => ({ id: null, name: "Platform" }),
}));

import { RoleMembership } from "./RoleMembership";

beforeEach(() => {
	state.inclusions = {
		"role-1": {
			role_id: "role-1",
			includes: [role("role-2", "Support Access", "Support permissions")],
			included_by: [role("role-3", "Operations")],
			effective_roles: [],
		},
		"role-2": {
			role_id: "role-2",
			includes: [role("role-4", "Read Knowledge")],
			included_by: [],
			effective_roles: [],
		},
		"role-3": {
			role_id: "role-3",
			includes: [],
			included_by: [],
			effective_roles: [],
		},
	};
	state.users = {
		"role-1": {
			users: [
				{
					id: "user-1",
					name: "Avery Morgan",
					email: "avery@example.com",
					organization_id: "org-1",
					organization_name: "Provider",
					organization_is_provider: true,
				},
			],
			total: 1,
		},
		"role-3": {
			users: [
				{
					id: "user-2",
					name: "Riley Chen",
					email: "riley@example.com",
				},
			],
			total: 1,
		},
	};
	state.roles = [
		role("role-2", "Support Access"),
		role("role-5", "Incident Manager"),
	];
	for (const fn of [
		state.include,
		state.exclude,
		state.assign,
		state.unassign,
	])
		fn.mockReset().mockResolvedValue(undefined);
});

const render = (canManage = true) =>
	renderWithProviders(
		<RoleMembership
			roleId="role-1"
			roleName="Help Desk"
			canManage={canManage}
		/>,
	);

describe("RoleMembership", () => {
	it("lists role and user members in one table and expands a role's members", async () => {
		const { user } = render();
		const members = screen.getByRole("region", { name: "Members" });
		const rows = within(members).getAllByRole("row");
		expect(rows[0]).toHaveTextContent("OrganizationNameDetails");
		expect(
			within(members).getByRole("link", { name: "Operations" }),
		).toHaveAttribute("href", "/roles/role-3/users");
		expect(within(members).getByText("Avery Morgan")).toBeVisible();
		expect(
			within(members).queryByText("Riley Chen"),
		).not.toBeInTheDocument();

		await user.click(
			within(members).getByRole("button", { name: "Expand Operations" }),
		);
		expect(within(members).getByText("Riley Chen")).toBeVisible();
		expect(within(members).getByText("Via Operations")).toBeInTheDocument();
	});

	it("expands inherited roles under Member Of", async () => {
		const { user } = render();
		const memberOf = screen.getByRole("region", { name: "Member Of" });
		expect(
			within(memberOf).queryByText("Read Knowledge"),
		).not.toBeInTheDocument();
		await user.click(
			within(memberOf).getByRole("button", {
				name: "Expand Support Access",
			}),
		);
		expect(within(memberOf).getByText("Read Knowledge")).toBeVisible();
	});

	it("adds a role member through the single Add dialog", async () => {
		const { user } = render();
		const members = screen.getByRole("region", { name: "Members" });
		await user.click(within(members).getByRole("button", { name: "Add" }));
		const dialog = screen.getByRole("dialog", { name: "Add Members" });
		await user.click(within(dialog).getByRole("radio", { name: "Roles" }));
		await user.click(
			within(dialog).getByRole("option", { name: /Incident Manager/ }),
		);
		await user.click(within(dialog).getByRole("button", { name: "Add 1" }));

		expect(state.include).toHaveBeenCalledWith({
			params: { path: { role_id: "role-5", included_role_id: "role-1" } },
		});
	});

	it("adds users through the same dialog", async () => {
		const { user } = render();
		const members = screen.getByRole("region", { name: "Members" });
		await user.click(within(members).getByRole("button", { name: "Add" }));
		const dialog = screen.getByRole("dialog", { name: "Add Members" });
		expect(
			within(dialog).queryByRole("option", { name: /Avery Morgan/ }),
		).not.toBeInTheDocument();
		await user.click(
			within(dialog).getByRole("option", { name: /Casey Lee/ }),
		);
		await user.click(within(dialog).getByRole("button", { name: "Add 1" }));

		expect(state.assign).toHaveBeenCalledWith({
			params: { path: { role_id: "role-1" } },
			body: { user_ids: ["user-9"] },
		});
	});

	it("confirms before removing an inherited role", async () => {
		const { user } = render();
		await user.click(
			screen.getByRole("button", { name: "Remove Support Access" }),
		);
		const dialog = screen.getByRole("alertdialog", {
			name: "Remove Support Access",
		});
		await user.click(
			within(dialog).getByRole("button", { name: "Remove" }),
		);

		expect(state.exclude).toHaveBeenCalledWith({
			params: { path: { role_id: "role-1", included_role_id: "role-2" } },
		});
	});

	it("keeps a server refusal visible in the Add dialog", async () => {
		state.include.mockRejectedValue({
			detail: "This inclusion would create a role cycle",
		});
		const { user } = render();
		const memberOf = screen.getByRole("region", { name: "Member Of" });
		await user.click(within(memberOf).getByRole("button", { name: "Add" }));
		const dialog = screen.getByRole("dialog", { name: "Add Member Of" });
		await user.click(
			within(dialog).getByRole("option", { name: /Incident Manager/ }),
		);
		await user.click(within(dialog).getByRole("button", { name: "Add 1" }));

		expect(within(dialog).getByRole("alert")).toHaveTextContent(
			"This inclusion would create a role cycle",
		);
	});

	it("lets non-admins manage users but not role relationships", () => {
		render(false);
		const memberOf = screen.getByRole("region", { name: "Member Of" });
		expect(
			within(memberOf).queryByRole("button", { name: "Add" }),
		).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Remove Support Access" }),
		).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Remove Operations" }),
		).not.toBeInTheDocument();
		expect(
			screen.getByRole("button", { name: "Remove Avery Morgan" }),
		).toBeVisible();
	});

	it("counts role and user members together", () => {
		render();
		expect(
			screen.getByRole("navigation", { name: "Members pagination" }),
		).toHaveTextContent("2 members");
	});

	it("removes selected role and user members together", async () => {
		const { user } = render();
		const members = screen.getByRole("region", { name: "Members" });
		await user.click(
			within(members).getByRole("checkbox", { name: "Select all" }),
		);
		await user.click(screen.getByRole("button", { name: "Remove 2" }));
		const dialog = screen.getByRole("alertdialog", {
			name: "Remove 2 members",
		});
		await user.click(
			within(dialog).getByRole("button", { name: "Remove" }),
		);

		expect(state.unassign).toHaveBeenCalledWith({
			params: { path: { role_id: "role-1" } },
			body: { user_ids: ["user-1"] },
		});
		expect(state.exclude).toHaveBeenCalledWith({
			params: { path: { role_id: "role-3", included_role_id: "role-1" } },
		});
	});

	it("keeps other selections after removing one row", async () => {
		const { user } = render();
		const members = screen.getByRole("region", { name: "Members" });
		await user.click(
			within(members).getByRole("checkbox", { name: "Select all" }),
		);
		await user.click(
			within(members).getByRole("button", {
				name: "Remove Avery Morgan",
			}),
		);
		await user.click(
			within(
				screen.getByRole("alertdialog", {
					name: "Remove Avery Morgan",
				}),
			).getByRole("button", { name: "Remove" }),
		);
		expect(
			await screen.findByRole("button", { name: "Remove 1" }),
		).toBeVisible();
	});

	it("keeps only unfinished rows after a partial bulk removal", async () => {
		state.exclude.mockRejectedValue({ detail: "Role edge is locked" });
		const { user } = render();
		const members = screen.getByRole("region", { name: "Members" });
		await user.click(
			within(members).getByRole("checkbox", { name: "Select all" }),
		);
		await user.click(screen.getByRole("button", { name: "Remove 2" }));
		await user.click(
			within(
				screen.getByRole("alertdialog", { name: "Remove 2 members" }),
			).getByRole("button", { name: "Remove" }),
		);

		const dialog = await screen.findByRole("alertdialog", {
			name: "Remove Operations",
		});
		expect(within(dialog).getByRole("alert")).toHaveTextContent(
			"Role edge is locked",
		);
		expect(state.unassign).toHaveBeenCalledTimes(1);
		// The selection bar sits behind the open dialog.
		expect(
			screen.getByRole("button", { name: "Remove 1", hidden: true }),
		).toBeInTheDocument();
	});
});
