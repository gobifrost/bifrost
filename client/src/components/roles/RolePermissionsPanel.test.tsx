import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen, waitFor, within } from "@/test-utils";
import { USER_ROLE_ID } from "@/lib/builtin-roles";
import type { components } from "@/lib/v1";
import type { PermissionCatalogEntry } from "@/services/access";

type Permissions = components["schemas"]["RolePermissionsResponse"];

const IDENTITY = [
	"organizations.read",
	"organizations.readwrite",
	"roleassignments.read",
	"roleassignments.readwrite",
	"roles.read",
	"roles.readwrite",
	"userlifecycle.readwrite",
	"users.read",
	"users.readwrite",
];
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
	entry("workflows", "Workflows", "Automation", { enforced: true }),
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
		description: "Configuration values and secret references.",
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
		identity_permissions: IDENTITY.map((p) => item(p, !isBuiltin)),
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
	useRolePermissions: (roleId: string) => ({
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

function domain(name: string) {
	return screen.getByRole("group", { name });
}

function areaHeadings() {
	return screen
		.getAllByRole("heading", { level: 2 })
		.map((heading) => heading.textContent);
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
	it("groups every catalog domain by area, with Identity & Access first", () => {
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		expect(areaHeadings()).toEqual([
			"Everyday Access",
			"Identity & Access",
			"Automation",
			"Data & Content",
			"Integrations & Secrets",
		]);
		const identity = screen.getByRole("region", {
			name: "Identity & Access",
		});
		expect(
			within(identity).getByRole("group", { name: "Users" }),
		).toBeVisible();
		expect(
			within(
				screen.getByRole("region", { name: "Automation" }),
			).getByRole("group", { name: "Agents" }),
		).toBeVisible();
	});

	it("saves the full grant draft after editing a non-identity domain", async () => {
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		const workflows = within(domain("Workflows"));
		const save = screen.getByRole("button", { name: "Save Permissions" });
		expect(workflows.getByRole("radio", { name: "None" })).toBeChecked();
		expect(save).toBeDisabled();

		await user.click(
			workflows.getByRole("radio", { name: "Read and Write Workflows" }),
		);
		await user.click(save);

		expect(state.mutateAsync).toHaveBeenCalledWith({
			params: { path: { role_id: "role-1" } },
			body: {
				grants: [
					"agents.readwrite",
					"users.read",
					"workflows.read",
					"workflows.readwrite",
				],
			},
		});
	});

	it("grants the available lower levels when selecting Read and Write", async () => {
		state.data = permissionsOf([]);
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		await user.click(
			within(domain("Agents")).getByRole("radio", {
				name: "Read and Write Agents",
			}),
		);
		await user.click(
			screen.getByRole("button", { name: "Save Permissions" }),
		);

		expect(state.mutateAsync.mock.calls[0][0].body.grants).toEqual([
			"agents.read",
			"agents.readbasic",
			"agents.readwrite",
		]);
	});

	it("toggles verbs and All permissions independently", async () => {
		state.data = permissionsOf(["agents.execute", "agents.readbasic"]);
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		const agents = within(domain("Agents"));
		const run = agents.getByRole("checkbox", { name: "Run Agents" });
		expect(run).toBeChecked();
		await user.click(run);
		await user.click(
			agents.getByRole("checkbox", { name: "Read All Agents" }),
		);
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

		await user.click(
			within(domain("Workflows")).getByRole("radio", {
				name: "Read Workflows",
			}),
		);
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

	it("offers only the actions a domain has", () => {
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		expect(
			within(domain("User Lifecycle"))
				.getAllByRole("radio")
				.map((radio) => radio.getAttribute("value")),
		).toEqual(["none", "readwrite"]);
	});

	it("offers editable permissions alongside a read-only held grant in the same domain", async () => {
		state.data = {
			...permissionsOf(["roles.readwrite"]),
			grantable_permissions: GRANTABLE.map((p) =>
				item(p, p !== "roles.readwrite"),
			),
		};
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		const roles = within(domain("Roles"));
		expect(roles.getByText("Read and Write Roles")).toBeVisible();
		expect(
			roles.queryByRole("radio", { name: "Read and Write Roles" }),
		).toBeNull();
		await user.click(roles.getByRole("radio", { name: "Read Roles" }));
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

		const secrets = within(domain("Secret Values"));
		expect(secrets.getByText("Read Secret Values")).toBeVisible();
		expect(secrets.queryByRole("radio")).toBeNull();
		expect(secrets.queryByRole("checkbox")).toBeNull();
	});

	it("labels Platform scope where the catalog specifies it", () => {
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		expect(
			within(domain("Workspace Files")).getByText("Platform"),
		).toBeVisible();
		expect(
			within(domain("Workflows")).getByText("Organization"),
		).toBeVisible();
	});

	it("shows inherited permissions as read-only, using the catalog labels", () => {
		state.data = {
			...permissionsOf(["users.read"]),
			inherited_permissions: [item("configs.read", false)],
		};
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		const inherited = screen.getByRole("region", {
			name: "Inherited Permissions",
		});
		expect(within(inherited).getByText("Read Configuration")).toBeVisible();
		expect(
			within(inherited).getByRole("link", { name: "Member Of" }),
		).toHaveAttribute("href", "/roles/role-1/users#member-of");
	});

	it("says once on an area when every domain there takes effect with R3b", () => {
		state.catalog = CATALOG.map((entry) =>
			entry.area === "Automation" ? { ...entry, enforced: false } : entry,
		);
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		const automation = screen.getByRole("region", { name: "Automation" });
		expect(
			within(automation).getAllByText("Takes Effect with R3b"),
		).toHaveLength(1);
		expect(
			within(domain("Agents")).queryByText("Takes Effect with R3b"),
		).toBeNull();
	});

	it("says it per domain in an area where only some take effect with R3b", () => {
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		const identity = screen.getByRole("region", {
			name: "Identity & Access",
		});
		expect(
			within(identity).getAllByText("Takes Effect with R3b"),
		).toHaveLength(1);
		expect(
			within(domain("User Lifecycle")).getByText("Takes Effect with R3b"),
		).toBeVisible();
		expect(
			within(domain("Users")).queryByText("Takes Effect with R3b"),
		).toBeNull();
	});

	it("shows backticked names in descriptions as code", () => {
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		const roles = domain("Roles");
		const code = within(roles).getByText("roleassignments");
		expect(code.tagName).toBe("CODE");
		expect(code).toHaveClass("font-mono");
		expect(roles.textContent).not.toContain("`");
	});

	it("lists every permission held in a read-only domain", () => {
		state.canManage = false;
		state.data = permissionsOf([
			"agents.read",
			"agents.readwrite",
			"agents.read.all",
		]);
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		expect(
			within(domain("Agents")).getByText(
				"Read Agents, Read and Write Agents, Read All Agents",
			),
		).toBeVisible();
	});

	it("marks privileged choices and explains what that means", () => {
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		expect(
			screen.getByText(/becomes a protected account/i),
		).toBeInTheDocument();
		const users = domain("Users");
		expect(
			within(users).getByRole("radio", { name: "Read and Write Users" })
				.parentElement?.textContent,
		).toContain("Privileged");
		expect(
			within(users).getByRole("radio", { name: "Read Users" })
				.parentElement?.textContent,
		).not.toContain("Privileged");
	});

	it("filters domains by title, domain or description", async () => {
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		const search = screen.getByRole("textbox", {
			name: "Search permissions",
		});
		await user.type(search, "secret");
		await waitFor(() =>
			expect(areaHeadings()).toEqual([
				"Everyday Access",
				"Integrations & Secrets",
			]),
		);
		expect(domain("Configuration")).toBeVisible();

		await user.clear(search);
		await user.type(search, "role assign");
		await waitFor(() =>
			expect(
				screen
					.getAllByRole("group")
					.map((group) => group.getAttribute("aria-labelledby")),
			).toEqual(["permission-roleassignments"]),
		);

		await user.clear(search);
		await user.type(search, "nothing like this");
		expect(
			await screen.findByText("No permissions match your search."),
		).toBeVisible();
	});

	it("keeps unsaved choices for domains the search hides", async () => {
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		await user.click(
			within(domain("Organizations")).getByRole("radio", {
				name: "Read Organizations",
			}),
		);
		await user.type(
			screen.getByRole("textbox", { name: "Search permissions" }),
			"users",
		);
		await waitFor(() =>
			expect(
				screen.queryByRole("group", { name: "Organizations" }),
			).toBeNull(),
		);
		await user.click(
			screen.getByRole("button", { name: "Save Permissions" }),
		);

		await waitFor(() => expect(state.mutateAsync).toHaveBeenCalled());
		expect(state.mutateAsync.mock.calls[0][0].body.grants).toEqual([
			"agents.readwrite",
			"organizations.read",
			"users.read",
		]);
	});

	it("shows a built-in role's permissions without edit controls", () => {
		state.data = permissionsOf(
			["users.read", "users.readwrite", "configs.read"],
			{ isBuiltin: true },
		);
		renderWithProviders(
			<RolePermissionsPanel roleId="operator" isBuiltin />,
		);

		expect(screen.queryByRole("radio")).not.toBeInTheDocument();
		expect(
			within(domain("Users")).getByText(
				"Read Users, Read and Write Users",
			),
		).toBeVisible();
		expect(
			within(domain("Configuration")).getByText("Read Configuration"),
		).toBeVisible();
		expect(
			screen.queryByRole("button", { name: "Save Permissions" }),
		).not.toBeInTheDocument();
	});

	it("describes Platform Admin instead of listing nothing", () => {
		state.data = permissionsOf([], { isBuiltin: true });
		renderWithProviders(
			<RolePermissionsPanel
				roleId="00000000-0000-0000-0000-000000000005"
				isBuiltin
			/>,
		);

		expect(
			screen.getByText(/holds every permission except reading secrets/i),
		).toBeInTheDocument();
	});

	it("is read-only for callers who can only view roles", () => {
		state.canManage = false;
		renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);

		expect(
			screen.getByText(
				/can view this role's permissions but not change/i,
			),
		).toBeInTheDocument();
		expect(screen.queryByRole("radio")).not.toBeInTheDocument();
		expect(within(domain("Users")).getByText("Read Users")).toBeVisible();
	});

	it.each([
		"Global privileged access is required to edit a privileged role",
		"A configured default base role cannot grant privileged access",
	])("shows the server refusal inline: %s", async (detail) => {
		state.mutateAsync.mockRejectedValue({ detail });
		const { user } = renderWithProviders(
			<RolePermissionsPanel roleId="role-1" isBuiltin={false} />,
		);
		await user.click(
			within(domain("Roles")).getByRole("radio", { name: "Read Roles" }),
		);
		await user.click(
			screen.getByRole("button", { name: "Save Permissions" }),
		);

		expect(await screen.findByRole("alert")).toHaveTextContent(detail);
	});
});
