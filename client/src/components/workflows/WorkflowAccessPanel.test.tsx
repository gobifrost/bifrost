import { beforeEach, describe, expect, it, vi } from "vitest";
import { screen, within } from "@testing-library/react";
import { renderWithProviders as render } from "@/test-utils";
import userEvent from "@testing-library/user-event";

import type { components } from "@/lib/v1";
import type { Identity } from "@/services/identities";
import type { PermissionCatalogEntry, UserAccessMap } from "@/services/access";
import type {
	AssignableRole,
	RecommendedAccess,
	RecommendedAccessItem,
} from "@/services/workflowAccess";

type Workflow = components["schemas"]["WorkflowMetadata"];

const CONTOSO = "11111111-1111-4111-8111-111111111111";
const FABRIKAM = "22222222-2222-4222-8222-222222222222";
const PROVIDER = "33333333-3333-4333-8333-333333333333";

function identity(overrides: Partial<Identity>): Identity {
	return {
		id: "identity-default",
		name: "Default Identity",
		identity_kind: "org_default",
		organization_id: CONTOSO,
		organization_name: "Contoso",
		base_role: { id: "role-user", name: "User" },
		additional_roles: [],
		workflows_using: 4,
		...overrides,
	} as Identity;
}

const DEFAULT = identity({});
const SYNC = identity({
	id: "identity-sync",
	name: "Contoso Sync",
	identity_kind: "custom",
	workflows_using: 1,
});

const state = vi.hoisted(() => ({
	identities: [] as Identity[],
	recommendations: undefined as RecommendedAccess | undefined,
	recommendationsError: null as Error | null,
	assignableRoles: [] as AssignableRole[],
	reach: [] as UserAccessMap["reach"],
	permissionCatalog: [] as PermissionCatalogEntry[],
}));
const setRunIdentity = vi.hoisted(() => ({ mutateAsync: vi.fn() }));
const createIdentity = vi.hoisted(() => ({ mutateAsync: vi.fn() }));
const grantToIdentity = vi.hoisted(() => ({
	grant: vi.fn(),
	grantedTo: vi.fn(),
}));
const accessMapFor = vi.hoisted(() => vi.fn());
const refetchRecommendations = vi.hoisted(() => vi.fn());

vi.mock("@/services/workflowAccess", async (importOriginal) => ({
	...(await importOriginal<typeof import("@/services/workflowAccess")>()),
	useWorkflowRunIdentities: () => ({ data: state.identities }),
	useWorkflowRecommendedAccess: () => ({
		data: state.recommendations,
		error: state.recommendationsError,
		isError: !!state.recommendationsError,
		refetch: refetchRecommendations,
	}),
	useSetWorkflowRunIdentity: () => ({ ...setRunIdentity, isPending: false }),
	useGrantToIdentity: (identityId: string | undefined) => {
		grantToIdentity.grantedTo(identityId);
		return {
			assignableRoles: state.assignableRoles,
			isPending: false,
			grant: grantToIdentity.grant,
		};
	},
}));

vi.mock("@/services/identities", async (importOriginal) => ({
	...(await importOriginal<typeof import("@/services/identities")>()),
	useCreateIdentity: () => ({ ...createIdentity, isPending: false }),
}));

vi.mock("@/services/access", () => ({
	usePermissionCatalog: () => ({ data: state.permissionCatalog }),
	useUserAccessMap: (id: string) => {
		accessMapFor(id);
		return { data: { reach: state.reach } };
	},
}));

vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({
		isPlatformAdmin: true,
		authorization: { provider_organization_id: PROVIDER },
	}),
}));

vi.mock("@/components/access/TestAccessPanel", () => ({
	TestAccessPanel: (props: {
		subjectId: string;
		defaultWorkflowId?: string;
		defaultOrganizationId?: string;
	}) => (
		<div data-testid="test-access">
			{props.subjectId} {props.defaultWorkflowId}{" "}
			{props.defaultOrganizationId}
		</div>
	),
}));

const toastSuccess = vi.hoisted(() => vi.fn());
vi.mock("sonner", () => ({ toast: { success: toastSuccess } }));

import { WorkflowAccessPanel } from "./WorkflowAccessPanel";

function makeWorkflow(overrides: Partial<Workflow> = {}): Workflow {
	return {
		id: "wf-1",
		name: "nightly_sync",
		display_name: "Nightly Sync",
		organization_id: CONTOSO,
		run_identity_id: null,
		permission_mode: "full",
		...overrides,
	} as Workflow;
}

/** What the server computed, for the identity the workflow runs as now. */
function recommendations(
	items: RecommendedAccessItem[],
	observedRuns = items.length ? 3 : 0,
	identityId = DEFAULT.id,
): RecommendedAccess {
	return {
		identity_id: identityId,
		observed_runs: observedRuns,
		window_days: 30,
		items,
	};
}

const POLICY_ROLE: RecommendedAccessItem = {
	kind: "policy_role",
	label: "Ticket Readers",
	detail: "A table or file policy the workflow uses checks for this role",
	organization_id: CONTOSO,
	grant: {
		role_id: "role-tickets",
		boundaries: [{ kind: "organization", organization_id: CONTOSO }],
	},
};

const REACH: RecommendedAccessItem = {
	kind: "reach",
	label: "Fabrikam",
	detail: "The workflow reads this organization, outside the identity's reach",
	organization_id: FABRIKAM,
	grant: null,
};

function assignableRole(overrides: Partial<AssignableRole>): AssignableRole {
	return {
		id: "role-tickets",
		name: "Ticket Readers",
		is_builtin: false,
		permissions: [],
		can_be_base: false,
		can_be_additional: true,
		boundary_kinds: ["organization"],
		provider_organization_allowed: false,
		fixed_boundaries: [],
		...overrides,
	};
}

function catalogEntry(
	domain: string,
	names: Record<string, string>,
): PermissionCatalogEntry {
	return {
		domain,
		names,
		title: domain,
		area: "Data & Content",
		description: "",
		who_should_hold: "",
		actions: ["read"],
		privileged: [],
		scope: "per_organization",
		enforced: true,
	};
}

beforeEach(() => {
	state.identities = [DEFAULT, SYNC];
	state.recommendations = recommendations([]);
	state.recommendationsError = null;
	refetchRecommendations.mockReset();
	state.assignableRoles = [];
	state.reach = [
		{
			kind: "home",
			organization_id: CONTOSO,
			organization_name: "Contoso",
			label: "Contoso (Home)",
		},
	];
	state.permissionCatalog = [
		catalogEntry("tickets", { "tickets.read": "Read Tickets" }),
		catalogEntry("secrets", { "secrets.read": "Read Secrets" }),
	];
	setRunIdentity.mutateAsync.mockReset();
	setRunIdentity.mutateAsync.mockResolvedValue({});
	createIdentity.mutateAsync.mockReset();
	grantToIdentity.grant.mockReset();
	grantToIdentity.grant.mockResolvedValue({});
	grantToIdentity.grantedTo.mockReset();
	accessMapFor.mockReset();
	toastSuccess.mockReset();
});

async function chooseIdentity(
	user: ReturnType<typeof userEvent.setup>,
	name: RegExp,
) {
	await user.click(
		screen.getByRole("combobox", { name: "Runs Unattended As" }),
	);
	await user.click(await screen.findByRole("option", { name }));
}

describe("WorkflowAccessPanel", () => {
	it("labels Full Access and explains its permissions stay within existing reach", () => {
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);
		expect(screen.getByText("Full Access")).toBeVisible();
		expect(
			screen.getByText(
				"Full Access adds every permission, including Secrets, within the run user's organization reach.",
			),
		).toBeVisible();
	});

	it("opens the shared conversion wizard for this workflow", () => {
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);
		expect(
			screen.getByRole("link", { name: "Review conversion proposal" }),
		).toHaveAttribute("href", "/workflows/convert?workflows=wf-1");
	});

	it("shows a pending Solution declaration and links an admin to review it", () => {
		render(
			<WorkflowAccessPanel
				workflow={makeWorkflow({
					is_solution_managed: true,
					solution_permission_request: {
						status: "pending",
						request_digest: "request-digest",
						requested_mode: "restricted",
						requested_permissions: ["tickets.read", "secrets.read"],
					},
				})}
			/>,
		);

		expect(
			screen.getByRole("heading", {
				name: "Solution Permission Request",
			}),
		).toBeVisible();
		expect(screen.getByText("Pending", { exact: true })).toBeVisible();
		expect(
			screen.getByText(
				"Declared permissions: Read Tickets, Read Secrets",
			),
		).toBeVisible();
		expect(
			screen.getByRole("link", { name: "Review Permission Request" }),
		).toHaveAttribute("href", "/workflows/convert?workflows=wf-1");
	});

	it("shows an approved Solution declaration while retaining the conversion link", () => {
		render(
			<WorkflowAccessPanel
				workflow={makeWorkflow({
					is_solution_managed: true,
					solution_permission_request: {
						status: "approved",
						request_digest: "request-digest",
						approved_digest: "request-digest",
						requested_mode: "restricted",
						requested_permissions: ["tickets.read"],
					},
				})}
			/>,
		);

		expect(screen.getByText("Approved", { exact: true })).toBeVisible();
		expect(
			screen.getByRole("link", { name: "Review conversion proposal" }),
		).toHaveAttribute("href", "/workflows/convert?workflows=wf-1");
	});

	it("labels Declared Permissions and explains it does not expand organization reach", () => {
		render(
			<WorkflowAccessPanel
				workflow={makeWorkflow({ permission_mode: "restricted" })}
			/>,
		);
		expect(screen.getByText("Declared Permissions")).toBeVisible();
		expect(
			screen.getByText(
				"Declared Permissions adds the workflow's configured permissions to the run user's own roles. It does not add organizations to their reach.",
			),
		).toBeVisible();
	});

	it("runs as its organization's default identity when it names none, saying where it belongs", () => {
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		expect(
			screen.getByRole("combobox", { name: "Runs Unattended As" }),
		).toHaveTextContent("Default IdentityContoso · Default");
	});

	it("lists each identity with its organization and kind", async () => {
		state.identities = [
			identity({
				id: "identity-global",
				identity_kind: "global_default",
				organization_id: null,
				organization_name: null,
			}),
			DEFAULT,
			SYNC,
		];
		const user = userEvent.setup();
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		await user.click(
			screen.getByRole("combobox", { name: "Runs Unattended As" }),
		);

		expect(
			screen.getAllByRole("option").map((option) => option.textContent),
		).toEqual([
			"Default IdentityGlobal · Default",
			"Default IdentityContoso · Default",
			"Contoso SyncContoso · Custom",
		]);
	});

	it("saves another identity, and the default as none", async () => {
		// The server's answer moves to the identity just saved.
		setRunIdentity.mutateAsync.mockImplementation(
			async ({ body }: { body: { run_identity_id: string | null } }) => {
				state.recommendations = recommendations(
					[],
					0,
					body.run_identity_id ?? DEFAULT.id,
				);
				return {};
			},
		);
		const user = userEvent.setup();
		const { rerender } = render(
			<WorkflowAccessPanel workflow={makeWorkflow()} />,
		);

		await chooseIdentity(user, /Contoso Sync/);
		expect(setRunIdentity.mutateAsync).toHaveBeenLastCalledWith({
			params: { path: { workflow_id: "wf-1" } },
			body: { run_identity_id: "identity-sync", clear_roles: false },
		});
		expect(toastSuccess).toHaveBeenLastCalledWith("Identity changed", {
			description:
				"Nightly Sync runs as Contoso Sync · Contoso when no person starts it",
		});
		rerender(<WorkflowAccessPanel workflow={makeWorkflow()} />);
		expect(
			screen.getByRole("combobox", { name: "Runs Unattended As" }),
		).toHaveTextContent("Contoso Sync");

		await chooseIdentity(user, /Default Identity/);
		expect(setRunIdentity.mutateAsync).toHaveBeenLastCalledWith({
			params: { path: { workflow_id: "wf-1" } },
			body: { run_identity_id: null, clear_roles: false },
		});
		expect(toastSuccess).toHaveBeenLastCalledWith("Identity changed", {
			description:
				"Nightly Sync runs as Default Identity · Contoso when no person starts it",
		});
	});

	it("shows why the identity can't be handed out and keeps the saved one", async () => {
		setRunIdentity.mutateAsync.mockRejectedValue({
			detail: "Contoso Sync holds powers you don't, so you can't make a workflow run as it",
		});
		const user = userEvent.setup();
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		await chooseIdentity(user, /Contoso Sync/);

		expect(await screen.findByRole("alert")).toHaveTextContent(
			"Contoso Sync holds powers you don't, so you can't make a workflow run as it",
		);
		expect(
			screen.getByRole("combobox", { name: "Runs Unattended As" }),
		).toHaveTextContent("Default Identity");
	});

	it("follows the identity the server says the workflow runs as, not the dialog's older copy", async () => {
		// The dialog still holds the workflow as it was opened (no identity),
		// but it has since been set to Contoso Sync: reopening the Access tab
		// must act on Contoso Sync.
		state.recommendations = recommendations([POLICY_ROLE], 3, SYNC.id);
		const user = userEvent.setup();
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		expect(
			screen.getByRole("combobox", { name: "Runs Unattended As" }),
		).toHaveTextContent("Contoso Sync");
		expect(screen.getByTestId("test-access")).toHaveTextContent(
			"identity-sync",
		);
		await user.click(
			screen.getByRole("button", { name: "Grant to Identity" }),
		);
		expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
		expect(grantToIdentity.grantedTo).toHaveBeenLastCalledWith(
			"identity-sync",
		);
		expect(grantToIdentity.grant).toHaveBeenCalledWith(POLICY_ROLE.grant);
	});

	it("waits to act on an identity until the server says which it is", () => {
		state.recommendations = undefined;
		render(
			<WorkflowAccessPanel
				workflow={makeWorkflow({ run_identity_id: "identity-sync" })}
			/>,
		);

		expect(
			screen.getByRole("combobox", { name: "Runs Unattended As" }),
		).toBeDisabled();
		expect(screen.queryByTestId("test-access")).not.toBeInTheDocument();
		expect(accessMapFor).toHaveBeenLastCalledWith(undefined);
	});

	it("acts on no identity while the server's answer is out of date", async () => {
		// A failed refresh keeps the last answer, which may name the identity
		// the workflow ran as before a change.
		state.recommendationsError = new Error("Network error");
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		expect(
			screen.getByRole("combobox", { name: "Runs Unattended As" }),
		).toBeDisabled();
		expect(
			screen.queryByRole("button", { name: "Grant to Identity" }),
		).not.toBeInTheDocument();
		expect(screen.queryByTestId("test-access")).not.toBeInTheDocument();
		expect(grantToIdentity.grantedTo).toHaveBeenLastCalledWith(undefined);
		expect(
			screen.getByText(
				"Couldn't load who this workflow runs as. Try again before changing it.",
			),
		).toBeInTheDocument();

		await userEvent.click(
			screen.getByRole("button", { name: "Try Again" }),
		);
		expect(refetchRecommendations).toHaveBeenCalled();
	});

	it("lets a Solution's workflow choose its own identity, which deploys keep", async () => {
		state.recommendations = recommendations([POLICY_ROLE]);
		const user = userEvent.setup();
		render(
			<WorkflowAccessPanel
				workflow={makeWorkflow({ is_solution_managed: true })}
			/>,
		);

		const section = screen.getByRole("region", {
			name: "Runs Unattended As",
		});
		expect(
			within(section).getByRole("combobox", {
				name: "Runs Unattended As",
			}),
		).toBeEnabled();
		expect(
			within(section).getByRole("button", {
				name: "Create a dedicated identity for this workflow",
			}),
		).toBeEnabled();
		expect(section).toHaveTextContent(
			"This workflow is managed by a Solution. The identity chosen here belongs to this install: deploys keep it, and exports leave it out.",
		);

		await user.click(
			screen.getByRole("button", { name: "Grant to Identity" }),
		);
		const dialog = await screen.findByRole("alertdialog");
		expect(
			within(dialog).getByRole("button", {
				name: "Create a Dedicated Identity Instead",
			}),
		).toBeInTheDocument();
		await user.click(within(dialog).getByRole("button", { name: "Grant" }));
		expect(grantToIdentity.grant).toHaveBeenCalledWith(POLICY_ROLE.grant);
		expect(screen.getByTestId("test-access")).toBeInTheDocument();

		await chooseIdentity(user, /Contoso Sync/);
		expect(setRunIdentity.mutateAsync).toHaveBeenLastCalledWith({
			params: { path: { workflow_id: "wf-1" } },
			body: { run_identity_id: "identity-sync", clear_roles: false },
		});
	});

	it("creates a dedicated identity named for the workflow and runs as it", async () => {
		createIdentity.mutateAsync.mockResolvedValue(
			identity({
				id: "identity-new",
				name: "Nightly Sync Identity",
				identity_kind: "custom",
				workflows_using: 0,
			}),
		);
		const user = userEvent.setup();
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		await user.click(
			screen.getByRole("button", {
				name: "Create a dedicated identity for this workflow",
			}),
		);

		expect(createIdentity.mutateAsync).toHaveBeenCalledWith({
			body: { name: "Nightly Sync Identity", organization_id: CONTOSO },
		});
		expect(setRunIdentity.mutateAsync).toHaveBeenCalledWith({
			params: { path: { workflow_id: "wf-1" } },
			body: { run_identity_id: "identity-new", clear_roles: false },
		});
	});

	it("shows why a dedicated identity's name is taken, without trying another", async () => {
		createIdentity.mutateAsync.mockRejectedValue({
			detail: 'An identity named "Nightly Sync Identity" already exists in Contoso',
		});
		const user = userEvent.setup();
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		await user.click(
			screen.getByRole("button", {
				name: "Create a dedicated identity for this workflow",
			}),
		);

		expect(await screen.findByRole("alert")).toHaveTextContent(
			'An identity named "Nightly Sync Identity" already exists in Contoso',
		);
		expect(createIdentity.mutateAsync).toHaveBeenCalledTimes(1);
		expect(setRunIdentity.mutateAsync).not.toHaveBeenCalled();
	});

	it("says no runs were observed yet, and the window it looked at", () => {
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		const section = screen.getByRole("region", {
			name: "Recommended Access",
		});
		expect(section).toHaveTextContent(
			"Based on this workflow's runs in the last 30 days, Default Identity · Contoso would also need:",
		);
		expect(section).toHaveTextContent("No Runs Observed Yet");
		expect(section).toHaveTextContent(
			"Recommendations appear after the workflow runs.",
		);
	});

	it("says nothing is missing when runs were observed", () => {
		state.recommendations = recommendations([], 5);
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		const section = screen.getByRole("region", {
			name: "Recommended Access",
		});
		expect(section).toHaveTextContent("Nothing Missing");
		expect(section).toHaveTextContent(
			"Default Identity · Contoso has everything these runs used.",
		);
		expect(section).not.toHaveTextContent("No Runs Observed Yet");
	});

	it("grants a custom identity a missing role right away", async () => {
		state.recommendations = recommendations([POLICY_ROLE], 3, SYNC.id);
		const user = userEvent.setup();
		render(
			<WorkflowAccessPanel
				workflow={makeWorkflow({ run_identity_id: "identity-sync" })}
			/>,
		);

		await user.click(
			screen.getByRole("button", { name: "Grant to Identity" }),
		);

		expect(grantToIdentity.grantedTo).toHaveBeenLastCalledWith(
			"identity-sync",
		);
		expect(grantToIdentity.grant).toHaveBeenCalledWith(POLICY_ROLE.grant);
		expect(toastSuccess).toHaveBeenLastCalledWith("Role granted", {
			description: "Contoso Sync · Contoso now holds Ticket Readers",
		});
	});

	it("confirms a grant to the default identity, naming every workflow it reaches", async () => {
		state.recommendations = recommendations([POLICY_ROLE]);
		const user = userEvent.setup();
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		await user.click(
			screen.getByRole("button", { name: "Grant to Identity" }),
		);

		const dialog = await screen.findByRole("alertdialog");
		expect(
			within(dialog).getByRole("heading", {
				name: "Grant to the Default Identity?",
			}),
		).toBeInTheDocument();
		expect(dialog).toHaveTextContent(
			"Applies to all 4 workflows in Contoso that run as the default identity. To give Ticket Readers to this workflow alone, create a dedicated identity and grant it there.",
		);
		expect(
			within(dialog)
				.getAllByRole("button")
				.map((button) => button.textContent),
		).toEqual(["Cancel", "Create a Dedicated Identity Instead", "Grant"]);
		expect(grantToIdentity.grant).not.toHaveBeenCalled();

		await user.click(within(dialog).getByRole("button", { name: "Grant" }));
		expect(grantToIdentity.grantedTo).toHaveBeenLastCalledWith(
			"identity-default",
		);
		expect(grantToIdentity.grant).toHaveBeenCalledWith(POLICY_ROLE.grant);
	});

	it("offers a dedicated identity instead of granting the default one", async () => {
		state.recommendations = recommendations([POLICY_ROLE]);
		createIdentity.mutateAsync.mockResolvedValue(
			identity({
				id: "identity-new",
				name: "Nightly Sync Identity",
				identity_kind: "custom",
			}),
		);
		const user = userEvent.setup();
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		await user.click(
			screen.getByRole("button", { name: "Grant to Identity" }),
		);
		await user.click(
			within(await screen.findByRole("alertdialog")).getByRole("button", {
				name: "Create a Dedicated Identity Instead",
			}),
		);

		expect(createIdentity.mutateAsync).toHaveBeenCalled();
		expect(setRunIdentity.mutateAsync).toHaveBeenCalledWith({
			params: { path: { workflow_id: "wf-1" } },
			body: { run_identity_id: "identity-new", clear_roles: false },
		});
		expect(grantToIdentity.grant).not.toHaveBeenCalled();
	});

	it("grants access to an organization outside the identity's reach with a role chosen for it", async () => {
		state.recommendations = recommendations([REACH], 3, SYNC.id);
		state.assignableRoles = [
			assignableRole({}),
			assignableRole({
				id: "role-base-only",
				name: "Base Only",
				can_be_additional: false,
			}),
		];
		const user = userEvent.setup();
		render(
			<WorkflowAccessPanel
				workflow={makeWorkflow({ run_identity_id: "identity-sync" })}
			/>,
		);

		await user.click(screen.getByRole("button", { name: "Grant Access" }));
		const dialog = await screen.findByRole("dialog", {
			name: "Grant Access to Fabrikam",
		});
		await user.click(
			within(dialog).getByRole("combobox", { name: "Role" }),
		);
		expect(
			screen.getAllByRole("option").map((option) => option.textContent),
		).toEqual(["Ticket Readers"]);
		await user.click(
			screen.getByRole("option", { name: "Ticket Readers" }),
		);
		await user.click(within(dialog).getByRole("button", { name: "Grant" }));

		expect(grantToIdentity.grantedTo).toHaveBeenLastCalledWith(
			"identity-sync",
		);
		expect(grantToIdentity.grant).toHaveBeenCalledWith({
			role_id: "role-tickets",
			boundaries: [{ kind: "organization", organization_id: FABRIKAM }],
		});
	});

	it("confirms granting access to the default identity", async () => {
		state.recommendations = recommendations([REACH]);
		state.assignableRoles = [assignableRole({})];
		const user = userEvent.setup();
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		await user.click(screen.getByRole("button", { name: "Grant Access" }));
		const dialog = await screen.findByRole("dialog", {
			name: "Grant Access to Fabrikam",
		});
		await user.click(
			within(dialog).getByRole("combobox", { name: "Role" }),
		);
		await user.click(
			screen.getByRole("option", { name: "Ticket Readers" }),
		);
		await user.click(within(dialog).getByRole("button", { name: "Grant" }));

		const confirm = await screen.findByRole("alertdialog");
		expect(confirm).toHaveTextContent(
			"Applies to all 4 workflows in Contoso that run as the default identity",
		);
		expect(grantToIdentity.grant).not.toHaveBeenCalled();
		await user.click(
			within(confirm).getByRole("button", { name: "Grant" }),
		);
		expect(grantToIdentity.grant).toHaveBeenCalledWith({
			role_id: "role-tickets",
			boundaries: [{ kind: "organization", organization_id: FABRIKAM }],
		});
	});

	it("shows a workflow role, and a role no grant meets, as information only", () => {
		state.recommendations = recommendations([
			{
				kind: "workflow_role",
				label: "Ticket Admins",
				detail: "Needed when the identity starts this workflow through the API: it must hold one of these roles",
				organization_id: null,
				grant: null,
			},
			{ ...POLICY_ROLE, label: "Org Admin", grant: null },
		]);
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		const section = screen.getByRole("region", {
			name: "Recommended Access",
		});
		expect(section).toHaveTextContent("Ticket Admins");
		expect(section).toHaveTextContent("Org Admin");
		expect(within(section).queryByRole("button")).toBeNull();
	});

	it("says where the identity reaches, and that a person's run uses theirs", () => {
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		const section = screen.getByRole("region", {
			name: "Runs Unattended As",
		});
		expect(section).toHaveTextContent(
			"Default Identity · Contoso can reach:Contoso (Home)",
		);
		expect(section).toHaveTextContent(
			"When a person starts this workflow, it runs as that person instead.",
		);
		expect(accessMapFor).toHaveBeenCalledWith("identity-default");
		expect(
			screen.queryByRole("region", { name: "Reach Summary" }),
		).not.toBeInTheDocument();
	});

	it("offers a dedicated identity as a link under the picker", () => {
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		const section = screen.getByRole("region", {
			name: "Runs Unattended As",
		});
		expect(
			within(section).getByRole("button", {
				name: "Create a dedicated identity for this workflow",
			}),
		).toHaveAttribute("data-variant", "link");
	});

	it("shows the access mode read-only", () => {
		render(<WorkflowAccessPanel workflow={makeWorkflow()} />);

		expect(screen.getByText("Access Mode")).toBeInTheDocument();
		expect(screen.getByText("Full Access")).toBeInTheDocument();
	});

	it("tests access as the identity, starting from this workflow and its organization", () => {
		const { rerender } = render(
			<WorkflowAccessPanel workflow={makeWorkflow()} />,
		);
		expect(screen.getByTestId("test-access")).toHaveTextContent(
			`identity-default wf-1 ${CONTOSO}`,
		);

		state.identities = [
			identity({
				id: "identity-global",
				identity_kind: "global_default",
				organization_id: null,
				organization_name: null,
			}),
		];
		state.recommendations = recommendations([], 0, "identity-global");
		rerender(
			<WorkflowAccessPanel
				workflow={makeWorkflow({ id: "wf-2", organization_id: null })}
			/>,
		);
		expect(screen.getByTestId("test-access")).toHaveTextContent(
			"identity-global wf-2 global",
		);
	});
});
