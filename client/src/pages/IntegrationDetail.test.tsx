import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen, waitFor, within } from "@/test-utils";
import type { IntegrationMappingsTabProps } from "@/components/integrations/IntegrationMappingsTab";

vi.mock("@/components/integrations/IntegrationWorkflowLinks", () => ({
	IntegrationWorkflowLinks: () => <div aria-label="Integration workflows" />,
}));

const mockUseAuthorization = vi.fn();
const mockUseIntegration = vi.fn();
const mockUseIntegrationInstances = vi.fn();
const mockUseOrganizations = vi.fn();
const mockExportEntities = vi.fn();
const mockBatchUpsert = vi.fn();
const mockCreateMapping = vi.fn();
const mockAuthorizeMapping = vi.fn();
const mockDisconnectMapping = vi.fn();

vi.mock("react-router-dom", async () => {
	const actual =
		await vi.importActual<typeof import("react-router-dom")>(
			"react-router-dom",
		);
	return { ...actual, useParams: () => ({ id: "integration-1" }) };
});

vi.mock("@/services/authorization", () => ({
	useAuthorization: () => mockUseAuthorization(),
}));

vi.mock("@/lib/api-client", () => ({
	$api: { useQuery: () => mockUseOrganizations() },
}));

vi.mock("@/services/integrations", () => ({
	useIntegration: () => mockUseIntegration(),
	useIntegrationInstances: () => mockUseIntegrationInstances(),
	useCreateIntegrationInstance: () => ({ isPending: false, mutateAsync: vi.fn() }),
	useUpdateIntegrationInstance: () => ({ isPending: false, mutateAsync: vi.fn() }),
	useDeleteIntegrationInstance: () => ({ isPending: false, mutateAsync: vi.fn() }),
	useUpdateMapping: () => ({ isPending: false, mutateAsync: vi.fn() }),
	useDeleteMapping: () => ({ isPending: false, mutateAsync: vi.fn() }),
	useUpdateIntegrationConfig: () => ({
		isPending: false,
		mutateAsync: vi.fn(),
	}),
	useTestIntegration: () => ({ isPending: false, mutateAsync: vi.fn() }),
	useBatchUpsertMappings: () => ({
		isPending: false,
		mutateAsync: (...args: unknown[]) => mockBatchUpsert(...args),
	}),
	useCreateMapping: () => ({
		isPending: false,
		mutateAsync: (...args: unknown[]) => mockCreateMapping(...args),
	}),
	useAuthorizeMapping: () => ({
		isPending: false,
		mutateAsync: (...args: unknown[]) => mockAuthorizeMapping(...args),
	}),
	useDisconnectMapping: () => ({
		isPending: false,
		mutateAsync: (...args: unknown[]) => mockDisconnectMapping(...args),
	}),
	useRefreshMapping: () => ({ isPending: false, mutateAsync: vi.fn() }),
	useUpdateIntegration: () => ({ isPending: false, mutateAsync: vi.fn() }),
	planOrgConfigSave: () => ({ kind: "noop" }),
}));

vi.mock("@/services/exportImport", () => ({
	exportEntities: (...args: unknown[]) => mockExportEntities(...args),
}));

vi.mock("@/hooks/useOAuth", () => ({
	useAuthorizeOAuthConnection: () => ({ isPending: false, mutate: vi.fn() }),
	useRefreshOAuthToken: () => ({ isPending: false, mutateAsync: vi.fn() }),
	useDeleteOAuthConnection: () => ({
		isPending: false,
		mutateAsync: vi.fn(),
	}),
}));

vi.mock("@/hooks/useIntegrationEntities", () => ({
	useIntegrationEntities: () => ({
		data: [],
		isLoading: false,
		isError: false,
	}),
}));

vi.mock("@/hooks/useAutoMatch", () => ({
	useAutoMatch: () => ({
		suggestions: new Map(),
		matchStats: null,
		isMatching: false,
		runAutoMatch: vi.fn(),
		acceptSuggestion: vi.fn(),
		rejectSuggestion: vi.fn(),
		acceptAll: vi.fn(() => []),
		clearSuggestions: vi.fn(),
	}),
}));

vi.mock("@/components/integrations/IntegrationPageHeader", () => ({
	IntegrationPageHeader: ({
		canManageDefinitions,
		canTestConnection,
		canExport,
		onExport,
		status,
	}: {
		canManageDefinitions: boolean;
		canTestConnection: boolean;
		canExport: boolean;
		onExport: () => void;
		status?: React.ReactNode;
	}) => (
		<div>
			{status}
			{canTestConnection && (
				<button type="button">Test Connection</button>
			)}
			{canManageDefinitions && <button type="button">Edit</button>}
			{canExport && (
				<button type="button" onClick={onExport}>
					Export
				</button>
			)}
			{canManageDefinitions && (
				<button type="button">Generate SDK</button>
			)}
		</div>
	),
}));

vi.mock("@/components/integrations/IntegrationOverview", () => ({
	IntegrationOAuthAlert: () => null,
	IntegrationStatusChips: ({
		canManageDefinitions,
	}: {
		canManageDefinitions: boolean;
	}) =>
		canManageDefinitions ? (
			<button type="button">Configure Defaults</button>
		) : null,
}));

vi.mock("@/components/integrations/IntegrationMappingsTab", () => ({
	IntegrationMappingsTab: ({
		canManageMapping,
		hasOAuth,
		orgsWithMappings,
		onUpdateOrgMapping,
		onConnectMapping,
		onDisconnectMapping,
	}: IntegrationMappingsTabProps) => (
		<div>
			{orgsWithMappings.map((org) => (
				<div key={org.id} role="group" aria-label={org.name}>
					<button
						type="button"
						onClick={() =>
							onUpdateOrgMapping(org.id, "entity-1", "Entity 1")
						}
					>
						Pick Entity
					</button>
					<button type="button" onClick={() => onConnectMapping(org)}>
						Connect
					</button>
					<button
						type="button"
						onClick={() => onDisconnectMapping(org)}
					>
						Disconnect
					</button>
				</div>
			))}
			{hasOAuth && <button type="button">Connect Organization</button>}
			{canManageMapping("provider-org") && (
				<button type="button">Edit Provider Mapping</button>
			)}
			{canManageMapping("customer-org") && (
				<button type="button">Edit Customer Mapping</button>
			)}
		</div>
	),
}));

vi.mock("@/components/integrations/ConfigOverridesTab", () => ({
	ConfigOverridesTab: () => null,
}));
vi.mock("@/components/integrations/IntegrationDefaultsDialog", () => ({
	IntegrationDefaultsDialog: () => null,
}));
vi.mock("@/components/integrations/IntegrationDeleteDialog", () => ({
	IntegrationDeleteDialog: () => null,
}));
vi.mock("@/components/integrations/CreateIntegrationDialog", () => ({
	CreateIntegrationDialog: () => null,
}));
vi.mock("@/components/integrations/GenerateSDKDialog", () => ({
	GenerateSDKDialog: () => null,
}));
vi.mock("@/components/integrations/IntegrationTestPanel", () => ({
	IntegrationTestPanel: () => null,
}));
vi.mock("@/components/oauth/CreateOAuthConnectionDialog", () => ({
	CreateOAuthConnectionDialog: () => null,
}));

import { IntegrationDetail } from "./IntegrationDetail";

function renderDetail() {
	return renderWithProviders(<IntegrationDetail />);
}

function setAuthorization({
	globalWrite = false,
	customerWrite = false,
	globalRead = false,
	customerRead = false,
}: {
	globalWrite?: boolean;
	customerWrite?: boolean;
	globalRead?: boolean;
	customerRead?: boolean;
}) {
	mockUseAuthorization.mockReturnValue({
		authorization: {
			home_organization_id: "customer-org",
			home_organization_name: "Customer",
		},
		canAt: (permission: string, target: { kind: string; id?: string }) => {
			if (permission === "integrations.readwrite") {
				return target.kind === "global"
					? globalWrite
					: customerWrite && target.id === "customer-org";
			}
			return target.kind === "global"
				? globalRead
				: customerRead && target.id === "customer-org";
		},
	});
}

describe("IntegrationDetail", () => {
	beforeEach(() => {
		mockBatchUpsert.mockReset();
		mockCreateMapping.mockReset();
		mockAuthorizeMapping.mockReset();
		mockDisconnectMapping.mockReset();
		mockUseIntegration.mockReturnValue({
			data: {
				id: "integration-1",
				definition_id: "integration-1",
				instance_key: "default",
				instance_name: "Default",
				is_default_instance: true,
				authentication_method: "config",
				name: "Slack",
				mappings: [],
				config_schema: [],
				has_oauth_config: false,
			},
			isLoading: false,
			isError: false,
			isFetching: false,
			refetch: vi.fn(),
		});
		mockUseIntegrationInstances.mockReturnValue({
			data: {
				instances: [
					{
						id: "integration-1",
						definition_id: "integration-1",
						key: "default",
						name: "Default",
						is_default: true,
						authentication_method: "config",
						has_oauth_config: false,
					},
				],
			},
			isLoading: false,
		});
		mockUseOrganizations.mockReturnValue({
			data: [
				{ id: "provider-org", name: "Provider" },
				{ id: "customer-org", name: "Customer" },
			],
			isLoading: false,
			isError: false,
			isFetching: false,
			refetch: vi.fn(),
		});
	});

	it("keeps the integration definition and mappings read-only for a reader", () => {
		setAuthorization({ globalRead: true, customerRead: true });
		renderDetail();

		expect(
			screen.getByRole("button", { name: "Test Connection" }),
		).toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Edit" }),
		).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Generate SDK" }),
		).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Configure Defaults" }),
		).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Edit Customer Mapping" }),
		).not.toBeInTheDocument();
	});

	it.each([
		["registered-client", true],
		[`${window.location.origin}/api/integrations/integration-1/personal/oauth/client-metadata.json`, false],
	] as const)("sets organization sign-in availability for %s", (clientId, allowShared) => {
		setAuthorization({ globalRead: true, globalWrite: true });
		const { data } = mockUseIntegration();
		data.has_oauth_config = true;
		data.oauth_config = { client_id: clientId, oauth_flow_type: "authorization_code" };
		renderDetail();

		const connect = screen.queryByRole("button", { name: "Connect Organization" });
		expect(Boolean(connect)).toBe(allowShared);
	});

	it("lets a managed-organization writer edit only its own mapping", () => {
		setAuthorization({ customerWrite: true, customerRead: true });
		renderDetail();

		expect(
			screen.queryByRole("button", { name: "Edit" }),
		).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Generate SDK" }),
		).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Edit Provider Mapping" }),
		).not.toBeInTheDocument();
		expect(
			screen.getByRole("button", { name: "Edit Customer Mapping" }),
		).toBeInTheDocument();
	});

	it("offers Global definition controls to a Global writer", () => {
		setAuthorization({ globalWrite: true, globalRead: true });
		renderDetail();

		expect(
			screen.getByRole("button", { name: "Edit" }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("button", { name: "Generate SDK" }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("button", { name: "Configure Defaults" }),
		).toBeInTheDocument();
	});

	it("exports only the current integration", async () => {
		mockExportEntities.mockResolvedValue(undefined);
		setAuthorization({ globalRead: true });
		const { user } = renderDetail();
		await user.click(screen.getByRole("button", { name: "Export" }));
		expect(mockExportEntities).toHaveBeenCalledWith("integrations", [
			"integration-1",
		]);
	});

	it("creates a missing mapping before connecting it, one action at a time", async () => {
		const open = vi.spyOn(window, "open").mockReturnValue(null);
		let authorize!: (value: { authorization_url: string }) => void;
		mockCreateMapping.mockResolvedValue({ id: "mapping-new" });
		mockAuthorizeMapping.mockReturnValue(
			new Promise((resolve) => {
				authorize = resolve;
			}),
		);
		mockDisconnectMapping.mockResolvedValue(undefined);
		mockUseIntegration().data.mappings = [
			{ id: "mapping-1", organization_id: "provider-org", entity_id: "e" },
		];
		setAuthorization({ customerWrite: true, customerRead: true });
		const { user } = renderDetail();
		const customer = within(screen.getByRole("group", { name: "Customer" }));

		await user.click(customer.getByRole("button", { name: "Connect" }));
		await waitFor(() => expect(mockAuthorizeMapping).toHaveBeenCalledOnce());
		expect(mockAuthorizeMapping.mock.calls[0]![0]).toEqual({
			params: {
				path: {
					integration_id: "integration-1",
					mapping_id: "mapping-new",
				},
			},
			body: {
				redirect_uri: `${window.location.origin}/oauth/callback/integration-1`,
			},
		});

		// The slot is taken until the first action settles, then free again.
		await user.click(customer.getByRole("button", { name: "Connect" }));
		expect(mockCreateMapping).toHaveBeenCalledOnce();
		authorize({ authorization_url: "https://idp.example.com/authorize" });
		await waitFor(() => expect(open).toHaveBeenCalledOnce());
		expect(open.mock.calls[0]![0]).toBe("https://idp.example.com/authorize");
		await user.click(customer.getByRole("button", { name: "Connect" }));
		await waitFor(() => expect(mockCreateMapping).toHaveBeenCalledTimes(2));
		open.mockRestore();
	});

	it("disconnects only an existing mapping the user can manage", async () => {
		mockDisconnectMapping.mockResolvedValue(undefined);
		mockUseIntegration().data.mappings = [
			{ id: "mapping-p", organization_id: "provider-org", entity_id: "p" },
			{ id: "mapping-c", organization_id: "customer-org", entity_id: "c" },
		];
		setAuthorization({ customerWrite: true, customerRead: true });
		const { user } = renderDetail();

		for (const name of ["Provider", "Customer"]) {
			const row = within(screen.getByRole("group", { name }));
			await user.click(row.getByRole("button", { name: "Disconnect" }));
		}
		await waitFor(() => expect(mockDisconnectMapping).toHaveBeenCalled());
		expect(mockDisconnectMapping.mock.calls).toEqual([
			[
				{
					params: {
						path: {
							integration_id: "integration-1",
							mapping_id: "mapping-c",
						},
					},
				},
			],
		]);
	});

	it("keeps a failed mapping save available to retry", async () => {
		mockBatchUpsert
			.mockRejectedValueOnce(new Error("offline"))
			.mockResolvedValueOnce({ created: 1, updated: 0, errors: [] });
		setAuthorization({ customerWrite: true, customerRead: true });
		const { user } = renderDetail();

		const customer = within(screen.getByRole("group", { name: "Customer" }));
		await user.click(customer.getByRole("button", { name: "Pick Entity" }));
		expect(await screen.findByRole("alert")).toHaveTextContent(
			"Unable to save mappings",
		);
		await user.click(
			screen.getByRole("button", { name: "Retry mapping save" }),
		);
		await waitFor(() =>
			expect(screen.queryByRole("alert")).not.toBeInTheDocument(),
		);
		expect(mockBatchUpsert).toHaveBeenCalledTimes(2);
		expect(mockBatchUpsert.mock.calls[1]).toEqual(
			mockBatchUpsert.mock.calls[0],
		);
		expect(mockBatchUpsert.mock.calls[0]![0].body.mappings).toEqual([
			{
				organization_id: "customer-org",
				entity_id: "entity-1",
				entity_name: "Entity 1",
			},
		]);
	});

	it("refuses to render a selected instance outside the routed definition", () => {
		mockUseIntegration.mockReturnValue({
			data: {
				id: "other-instance",
				definition_id: "other-definition",
				instance_key: "other",
				instance_name: "Other",
				is_default_instance: false,
				authentication_method: "config",
				name: "Other Integration",
				mappings: [],
				config_schema: [],
				has_oauth_config: false,
			},
			isLoading: false,
			isError: false,
			isFetching: false,
			refetch: vi.fn(),
		});
		mockUseIntegrationInstances.mockReturnValue({
			data: {
				instances: [
					{
						id: "integration-1",
						definition_id: "integration-1",
						key: "default",
						name: "Default",
						is_default: true,
						authentication_method: "config",
						has_oauth_config: false,
					},
				],
			},
			isLoading: false,
		});
		setAuthorization({ globalRead: true });
		renderDetail();

		expect(
			screen.getByRole("heading", { name: "Connection instance not found" }),
		).toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Test Connection" }),
		).not.toBeInTheDocument();
	});
});
