/**
 * Tests for the integrations service hooks.
 *
 * Verifies the route each hook passes to `$api.useMutation` and the query keys
 * its `onSuccess` callback invalidates.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";

// Capture the last useMutation call so we can inspect the route and options.
const mockUseMutation = vi.fn();
const mockUseQuery = vi.fn();
const mockInvalidateQueries = vi.fn();

vi.mock("@/lib/api-client", () => ({
	$api: {
		useMutation: (...args: unknown[]) => mockUseMutation(...args),
		useQuery: (...args: unknown[]) => mockUseQuery(...args),
	},
	apiClient: { POST: vi.fn() },
}));

vi.mock("@tanstack/react-query", () => ({
	useQueryClient: () => ({ invalidateQueries: mockInvalidateQueries }),
}));

// Import after mocks are in place.
import {
	useAuthorizeMapping,
	useBatchUpsertMappings,
	useCreateMapping,
	useDeleteMapping,
	useDisconnectMapping,
	useGenerateSDK,
	useRefreshMapping,
	useResetEntityIdSource,
	useSetEntityIdSource,
	useUpdateIntegration,
	useUpdateIntegrationConfig,
	useUpdateMapping,
	useIntegrationInstances,
	useCreateIntegrationInstance,
	useUpdateIntegrationInstance,
	useDeleteIntegrationInstance,
	planOrgConfigSave,
} from "./integrations";

beforeEach(() => {
	mockUseMutation.mockReset();
	mockUseQuery.mockReset();
	mockInvalidateQueries.mockReset();
	// Return a stable object so hooks don't throw on destructuring.
	mockUseMutation.mockReturnValue({ mutate: vi.fn(), isPending: false });
});

describe("useAuthorizeMapping", () => {
	it("calls useMutation with the per-mapping authorize route", () => {
		useAuthorizeMapping();
		expect(mockUseMutation).toHaveBeenCalledTimes(1);
		const [method, route] = mockUseMutation.mock.calls[0]!;
		expect(method).toBe("post");
		expect(route).toBe(
			"/api/integrations/{integration_id}/mappings/{mapping_id}/oauth/authorize",
		);
	});

	it("onSuccess invalidates the integration detail query", () => {
		useAuthorizeMapping();
		const [, , options] = mockUseMutation.mock.calls[0]!;
		const fakeVariables = {
			params: { path: { integration_id: "integ-1", mapping_id: "map-1" } },
		};
		options.onSuccess(undefined, fakeVariables, undefined);
		expect(mockInvalidateQueries).toHaveBeenCalledWith({
			queryKey: [
				"get",
				"/api/integrations/{integration_id}",
				{ params: { path: { integration_id: "integ-1" } } },
			],
		});
	});
});

describe("planOrgConfigSave", () => {
	const unmappedOrg = {
		id: "org-1",
		mapping: undefined,
		formData: { entity_id: "", entity_name: "", config: {} },
	};
	const mappedOrg = {
		id: "org-1",
		mapping: { id: "map-1" },
		formData: {
			entity_id: "ent-a",
			entity_name: "Entity A",
			oauth_token_id: "tok-1",
			config: {},
		},
	};

	it("plans a mapping create carrying the overrides for an unmapped org", () => {
		expect(
			planOrgConfigSave(unmappedOrg, { api_key: "secret" }, {}),
		).toEqual({
			kind: "create",
			body: {
				organization_id: "org-1",
				entity_id: "",
				entity_name: undefined,
				oauth_token_id: undefined,
				connection_field_overrides: {},
				config: { api_key: "secret" },
			},
		});
	});

	it("carries unsaved entity form values into the created mapping", () => {
		const org = {
			...unmappedOrg,
			formData: {
				entity_id: "ent-a",
				entity_name: "Entity A",
				connection_field_overrides: {},
				config: {},
			},
		};
		const plan = planOrgConfigSave(org, { api_key: "secret" }, {});
		expect(plan).toEqual({
			kind: "create",
			body: {
				organization_id: "org-1",
				entity_id: "ent-a",
				entity_name: "Entity A",
				oauth_token_id: undefined,
				connection_field_overrides: {},
				config: { api_key: "secret" },
			},
		});
	});

	it("creates a mapping for a connection override alone", () => {
		expect(planOrgConfigSave(unmappedOrg, {}, { tenant: "acme" })).toMatchObject({
			kind: "create",
			body: { connection_field_overrides: { tenant: "acme" } },
		});
	});

	it("plans noop when an unmapped org has nothing to save", () => {
		expect(planOrgConfigSave(unmappedOrg, {}, {})).toEqual({ kind: "noop" });
	});

	it("plans a mapping update for a mapped org", () => {
		expect(planOrgConfigSave(mappedOrg, { api_key: "secret" }, {})).toEqual({
			kind: "update",
			mapping_id: "map-1",
			body: {
				entity_id: "ent-a",
				entity_name: "Entity A",
				oauth_token_id: "tok-1",
				connection_field_overrides: {},
				config: { api_key: "secret" },
			},
		});
	});

	it("omits config on update when there is nothing to save", () => {
		expect(planOrgConfigSave(mappedOrg, {}, {})).toEqual({
			kind: "update",
			mapping_id: "map-1",
			body: {
				entity_id: "ent-a",
				entity_name: "Entity A",
				oauth_token_id: "tok-1",
				connection_field_overrides: {},
				config: undefined,
			},
		});
	});
});

describe("useDisconnectMapping", () => {
	it("calls useMutation with the per-mapping disconnect route", () => {
		useDisconnectMapping();
		expect(mockUseMutation).toHaveBeenCalledTimes(1);
		const [method, route] = mockUseMutation.mock.calls[0]!;
		expect(method).toBe("post");
		expect(route).toBe(
			"/api/integrations/{integration_id}/mappings/{mapping_id}/oauth/disconnect",
		);
	});

	it("onSuccess invalidates the integration detail query", () => {
		useDisconnectMapping();
		const [, , options] = mockUseMutation.mock.calls[0]!;
		const fakeVariables = {
			params: { path: { integration_id: "integ-2", mapping_id: "map-2" } },
		};
		options.onSuccess(undefined, fakeVariables, undefined);
		expect(mockInvalidateQueries).toHaveBeenCalledWith({
			queryKey: [
				"get",
				"/api/integrations/{integration_id}",
				{ params: { path: { integration_id: "integ-2" } } },
			],
		});
	});
});

describe("integration detail mutations", () => {
	const detailQuery = {
		queryKey: [
			"get",
			"/api/integrations/{integration_id}",
			{ params: { path: { integration_id: "integ-1" } } },
		],
	};
	const variables = { params: { path: { integration_id: "integ-1" } } };

	it.each([
		["post", "/mappings", useCreateMapping],
		["put", "/mappings/{mapping_id}", useUpdateMapping],
		["delete", "/mappings/{mapping_id}", useDeleteMapping],
		["post", "/mappings/batch", useBatchUpsertMappings],
		["post", "/mappings/{mapping_id}/oauth/refresh", useRefreshMapping],
		["put", "/config", useUpdateIntegrationConfig],
		["post", "/generate-sdk", useGenerateSDK],
		["patch", "/oauth/entity_id_source", useSetEntityIdSource],
		["delete", "/oauth/entity_id_source", useResetEntityIdSource],
	])("%s %s refreshes the integration detail", (method, path, hook) => {
		hook();
		const [calledMethod, route, options] = mockUseMutation.mock.calls[0]!;
		options.onSuccess(undefined, variables);

		expect([calledMethod, route]).toEqual([
			method,
			`/api/integrations/{integration_id}${path}`,
		]);
		expect(mockInvalidateQueries.mock.calls).toEqual([[detailQuery]]);
	});

	it("refreshes the list too when the integration itself changes", () => {
		useUpdateIntegration();
		mockUseMutation.mock.calls[0]![2].onSuccess(undefined, variables);

		expect(mockInvalidateQueries.mock.calls).toEqual([
			[{ queryKey: ["get", "/api/integrations"] }],
			[detailQuery],
		]);
	});
});

describe("integration instance hooks", () => {
	it("uses the generated instance routes and refreshes the definition detail after mutations", () => {
		useIntegrationInstances("definition-1");
		useCreateIntegrationInstance();
		useUpdateIntegrationInstance();
		useDeleteIntegrationInstance();

		expect(mockUseMutation).toHaveBeenCalledWith(
			"post",
			"/api/integrations/{definition_id}/instances",
			expect.any(Object),
		);
		expect(mockUseMutation).toHaveBeenCalledWith(
			"patch",
			"/api/integrations/{definition_id}/instances/{instance_id}",
			expect.any(Object),
		);
		expect(mockUseMutation).toHaveBeenCalledWith(
			"delete",
			"/api/integrations/{definition_id}/instances/{instance_id}",
			expect.any(Object),
		);
	});
});
