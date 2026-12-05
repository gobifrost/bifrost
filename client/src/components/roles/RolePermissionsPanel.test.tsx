import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen, waitFor, within } from "@/test-utils";
import { USER_ROLE_ID } from "@/lib/builtin-roles";
import type { components } from "@/lib/v1";
import type { PermissionCatalogEntry } from "@/services/access";

type Permissions = components["schemas"]["RolePermissionsResponse"];

const RUNTIME = ["agents.execute", "ai.execute", "chat.execute"];
const PRIVILEGED = new Set([
	"users.readwrite",
	"userlifecycle.readwrite",
	"roles.readwrite",
	"roleassignments.readwrite",
	"organizations.readwrite",
	"configs.readwrite",
	"repository.read",
	"secrets.read",
]);

function entry(
	domain: string,
	title: string,
	area: PermissionCatalogEntry["area"],
	{
		enforced = false,
		description = `What ${title} covers.`,
		scope = "per_organization",
		names = {
			[`${domain}.read`]: `Read ${title}`,
			[`${domain}.readwrite`]: `Read and Write ${title}`,
		},
	}: {
		enforced?: boolean;
		description?: string;
		scope?: PermissionCatalogEntry["scope"];
		names?: Record<string, string>;
	} = {},
): PermissionCatalogEntry {
	return {
		domain,
		title,
		area,
		description,
		who_should_hold: "Anyone who needs it.",
		actions: Object.keys(names).map((permission) =>
			permission.slice(domain.length + 1),
		),
		names,
		privileged: [...PRIVILEGED].filter((p) => p.startsWith(`${domain}.`)),
		scope,
		enforced,
	};
}

// Sorted by area then title, as the server sends it.
const CATALOG: PermissionCatalogEntry[] = [
	entry("chat", "Chat", "Automation", {
		names: { "chat.execute": "Use Chat" },
		enforced: true,
	}),
	entry("ai", "AI", "Automation", {
		names: { "ai.execute": "Use AI" },
		enforced: true,
	}),
	entry("agents", "Agents", "Automation", {
		names: {
			"agents.readbasic": "Read Basic Agents",
			"agents.read": "Read Agents",
			"agents.execute": "Run Agents",
			"agents.readwrite": "Read and Write Agents",
			"agents.read.all": "Read All Agents",
		},
	}),
	entry("workflows", "Workflows", "Automation", {
		enforced: true,
		names: {
			"workflows.read": "Read Workflows",
			"workflows.readwrite": "Read and Write Workflows",
			"workflows.execute": "Run Workflows",
		},
	}),
	entry("repository", "Workspace Files", "Data & Content", {
		scope: "platform_wide",
		enforced: true,
	}),
	entry("tables", "Tables", "Data & Content"),
	entry("userlifecycle", "User Lifecycle", "Identity & Access", {
		names: {
			"userlifecycle.readwrite": "Read and Write User Lifecycle",
		},
	}),
	entry("organizations", "Organizations", "Identity & Access", {
		enforced: true,
	}),
	entry("roleassignments", "Role Assignments", "Identity & Access", {
		enforced: true,
	}),
	entry("roles", "Roles", "Identity & Access", {
		enforced: true,
		description:
			"Role definitions. Assigning roles to users is `roleassignments`.",
	}),
	entry("users", "Users", "Identity & Access", { enforced: true }),
	entry("configs", "Configuration", "Integrations & Secrets", {
		description:
			"Configuration values and secret references used by workflows.",
		scope: "varies",
	}),
	entry("secrets", "Secret Values", "Integrations & Secrets", {
		names: { "secrets.read": "Read Secret Values" },
	}),
];

const GRANTABLE = CATALOG.flatMap(({ domain, actions }) =>
	actions.map((action) => `${domain}.${action}`),
).filter((permission) => permission !== "secrets.read");

function item(permission: string, editable: boolean) {
	return { permission, editable, privileged: PRIVILEGED.has(permission) };
}

function permissionsOf(
	held: string[],
	{ isBuiltin = false }: { isBuiltin?: boolean } = {},
): Permissions {
	return {
		role_id: "role-1",
		is_builtin: isBuiltin,
		permissions: held.map((p) =>
			item(p, !isBuiltin && GRANTABLE.includes(p)),
		),
		identity_permissions: [],
		runtime_permissions: RUNTIME.map((p) => item(p, !isBuiltin)),
		grantable_permissions: GRANTABLE.map((p) => item(p, !isBuiltin)),
		inherited_permissions: [],
	};
}

const state = vi.hoisted(() => ({
	data: undefined as Permissions | undefined,
	userData: undefined as Permissions | undefined,
	canManage: true,
	catalog: [] as PermissionCatalogEntry[],
	mutateAsync: vi.fn(),
}));

vi.mock("@/hooks/useRoles", () => ({
	useRolePermissions: (roleId?: string) => ({
		data: roleId === USER_ROLE_ID ? state.userData : state.data,
		isError: false,
		isFetching: false,
		refetch: vi.fn(),
	}),
	useUpdateRolePermissions: () => ({
		mutateAsync: state.mutateAsync,
		isPending: false,
	}),
}));

vi.mock("@/services/access", () => ({
	usePermissionCatalog: () => ({
		data: state.catalog,
		isError: false,
		isFetching: false,
		refetch: vi.fn(),
	}),
}));

vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({
		meets: () => state.canManage,
	}),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn() } }));

import { RolePermissionsPanel } from "./RolePermissionsPanel";

function permissionRow(name: string) {
	return screen.getByText(name, { exact: true }).closest("tr")!;
}

function grant(name: string) {
	return screen.getByRole("checkbox", { name });
}

beforeEach(() => {
	state.catalog = CATALOG;
	state.data = permissionsOf(["users.read", "agents.readwrite"]);
	state.userData = permissionsOf(RUNTIME, { isBuiltin: true });
	state.canManage = true;
	state.mutateAsync.mockReset();
	state.mutateAsync.mockResolvedValue(state.data);
});

describe("RolePermissionsPanel", () => {
	it("puts a resource description and its grant choices in the same row", () => {
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		const table = within(
			screen.getByRole("table", { name: "Permissions" }),
		);
		expect(table.getAllByRole("checkbox")).toHaveLength(GRANTABLE.length);
		const workflows = within(permissionRow("Run Workflows"));
		expect(
			workflows.getByRole("heading", { name: "Workflows" }),
		).toBeVisible();
		expect(workflows.getByText("What Workflows covers.")).toBeVisible();
		expect(workflows.getAllByRole("checkbox")).toHaveLength(3);
		expect(
			table.queryByRole("checkbox", { name: "Read Secret Values" }),
		).toBeNull();
		expect(
			screen.queryByRole("heading", { name: "Everyday Access" }),
		).toBeNull();
	});

	it("saves a workflow write grant without adding a read grant", async () => {
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		const write = grant("Read and Write Workflows");
		const save = screen.getByRole("button", { name: "Save Permissions" });
		expect(write).not.toBeChecked();
		expect(save).toBeDisabled();

		await user.click(write);
		expect(grant("Read Workflows")).not.toBeChecked();
		await user.click(save);

		expect(state.mutateAsync).toHaveBeenCalledWith({
			params: { path: { role_id: "role-1" } },
			body: {
				grants: [
					"agents.readwrite",
					"users.read",
					"workflows.readwrite",
				],
			},
		});
	});

	it("toggles verbs and All permissions independently", async () => {
		state.data = permissionsOf(["agents.execute", "agents.readbasic"]);
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		await user.click(grant("Run Agents"));
		await user.click(grant("Read All Agents"));
		await user.click(
			screen.getByRole("button", { name: "Save Permissions" }),
		);

		expect(state.mutateAsync.mock.calls[0][0].body.grants).toEqual([
			"agents.read.all",
			"agents.readbasic",
		]);
	});

	it("uses User defaults while keeping other choices in the draft", async () => {
		state.data = permissionsOf(["users.read"]);
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		await user.click(grant("Read Workflows"));
		await user.click(
			screen.getByRole("button", { name: "Use User Defaults" }),
		);
		await user.click(
			screen.getByRole("button", { name: "Save Permissions" }),
		);

		expect(state.mutateAsync.mock.calls[0][0].body.grants).toEqual([
			"agents.execute",
			"ai.execute",
			"chat.execute",
			"users.read",
			"workflows.read",
		]);
	});

	it("preserves a held grant that the server marks read-only", async () => {
		state.data = {
			...permissionsOf(["roles.readwrite"]),
			grantable_permissions: GRANTABLE.map((p) =>
				item(p, p !== "roles.readwrite"),
			),
		};
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		expect(
			screen.queryByRole("checkbox", { name: "Read and Write Roles" }),
		).toBeNull();
		await user.click(grant("Read Roles"));
		await user.click(
			screen.getByRole("button", { name: "Save Permissions" }),
		);

		expect(state.mutateAsync.mock.calls[0][0].body.grants).toEqual([
			"roles.read",
			"roles.readwrite",
		]);
	});

	it("shows held decryption access as read-only", () => {
		state.data = permissionsOf(["secrets.read"]);
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		expect(
			within(permissionRow("Read Secret Values")).queryByRole("checkbox"),
		).toBeNull();
		expect(permissionRow("Read Secret Values")).toHaveTextContent(
			"Read Only",
		);
	});

	it("shows scope at the resource level", () => {
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		expect(permissionRow("Read Workspace Files")).toHaveTextContent(
			"Platform",
		);
		expect(permissionRow("Read Workflows")).toHaveTextContent(
			"Organization",
		);
		expect(permissionRow("Read Configuration")).toHaveTextContent("Varies");
	});

	it("marks an inherited grant in the same row as its direct checkbox", () => {
		state.data = {
			...permissionsOf([]),
			inherited_permissions: [item("configs.read", false)],
		};
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		const row = within(permissionRow("Read Configuration"));
		expect(
			row.getByRole("checkbox", { name: "Read Configuration" }),
		).not.toBeChecked();
		expect(
			row.getByRole("link", {
				name: "Inherited Read Configuration, view Member Of",
			}),
		).toHaveAttribute("href", "/roles/role-1/users#member-of");
	});

	it("shows enforcement status on the affected resource", () => {
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		expect(permissionRow("Read Agents")).toHaveTextContent(
			"Not Enforced Yet",
		);
		expect(permissionRow("Read Workflows")).not.toHaveTextContent(
			"Not Enforced Yet",
		);
	});

	it("puts privileged guidance next to the save action only when adding privilege", async () => {
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		expect(
			grant("Read and Write Users").closest("label")?.parentElement,
		).toHaveTextContent("Privileged");
		expect(
			grant("Read Users").closest("label")?.parentElement,
		).not.toHaveTextContent("Privileged");
		expect(
			screen.queryByText(/makes holders protected accounts/),
		).toBeNull();
		await user.click(grant("Read and Write Users"));
		expect(screen.getByRole("status")).toHaveTextContent(
			"makes holders protected accounts",
		);
		await user.click(
			screen.getByRole("button", { name: "Discard Changes" }),
		);
		expect(grant("Read and Write Users")).not.toBeChecked();
		expect(screen.queryByRole("status")).toBeNull();
	});

	it("filters across the list by permission name, key, or catalog description", async () => {
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		const search = screen.getByRole("textbox", {
			name: "Search permissions",
		});
		await user.type(search, "secret references");
		await waitFor(() =>
			expect(screen.getAllByRole("checkbox")).toHaveLength(2),
		);
		expect(grant("Read Configuration")).toBeVisible();

		await user.clear(search);
		await user.type(search, "workflows.readwrite");
		await waitFor(() =>
			expect(screen.getAllByRole("checkbox")).toHaveLength(1),
		);
		expect(grant("Read and Write Workflows")).toBeVisible();

		await user.clear(search);
		await user.type(search, "read and write workflows");
		await waitFor(() =>
			expect(screen.getAllByRole("checkbox")).toHaveLength(1),
		);
		expect(grant("Read and Write Workflows")).toBeVisible();

		await user.clear(search);
		await user.type(search, "workflows");
		await waitFor(() =>
			expect(screen.getAllByRole("checkbox")[0]).toBe(
				grant("Read and Write Workflows"),
			),
		);

		await user.clear(search);
		await user.type(search, "nothing like this");
		expect(
			await screen.findByText("No permissions match your search."),
		).toBeVisible();
	});

	it("preserves draft grants across searches", async () => {
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		await user.click(grant("Read Organizations"));
		await user.type(
			screen.getByRole("textbox", { name: "Search permissions" }),
			"users",
		);
		await waitFor(() =>
			expect(
				screen.queryByRole("checkbox", { name: "Read Organizations" }),
			).toBeNull(),
		);
		await user.click(
			screen.getByRole("button", { name: "Save Permissions" }),
		);

		expect(state.mutateAsync.mock.calls[0][0].body.grants).toEqual([
			"agents.readwrite",
			"organizations.read",
			"users.read",
		]);
	});

	it("shows only held and inherited permissions for a built-in role", () => {
		state.data = permissionsOf(
			["users.read", "users.readwrite", "configs.read"],
			{ isBuiltin: true },
		);
		renderWithProviders(
			<RolePermissionsPanel roleId="operator" isBuiltin />,
		);

		expect(screen.queryByRole("checkbox")).toBeNull();
		expect(screen.getAllByRole("row")).toHaveLength(3);
		expect(permissionRow("Read Users")).toBeVisible();
		expect(permissionRow("Read and Write Users")).toBeVisible();
		expect(
			screen.queryByRole("button", { name: "Save Permissions" }),
		).toBeNull();
	});

	it("describes Platform Admin's wildcard", () => {
		state.data = permissionsOf([], { isBuiltin: true });
		renderWithProviders(
			<RolePermissionsPanel
				roleId="00000000-0000-0000-0000-000000000005"
				isBuiltin
			/>,
		);

		expect(
			screen.getByText(/holds every permission except reading secrets/i),
		).toBeVisible();
	});

	it("shows held permissions without edit controls for read-only callers", () => {
		state.canManage = false;
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		expect(screen.queryByRole("checkbox")).toBeNull();
		expect(
			screen.queryByRole("button", { name: "Use User Defaults" }),
		).toBeNull();
		expect(permissionRow("Read Users")).toBeVisible();
	});

	it.each([
		"Global privileged access is required to edit a privileged role",
		"A configured default base role cannot grant privileged access",
	])("shows the server refusal inline: %s", async (detail) => {
		state.mutateAsync.mockRejectedValue({ detail });
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		await user.click(grant("Read Roles"));
		await user.click(
			screen.getByRole("button", { name: "Save Permissions" }),
		);

		expect(await screen.findByRole("alert")).toHaveTextContent(detail);
	});
});
