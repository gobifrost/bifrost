import { beforeEach, describe, expect, it, vi } from "vitest";

const mockUseQuery = vi.fn();
const mockUseMutation = vi.fn();
const mockInvalidateQueries = vi.fn();

vi.mock("@/lib/api-client", () => ({
	$api: {
		useQuery: (...args: unknown[]) => mockUseQuery(...args),
		useMutation: (...args: unknown[]) => mockUseMutation(...args),
	},
}));

vi.mock("@tanstack/react-query", () => ({
	useQueryClient: () => ({ invalidateQueries: mockInvalidateQueries }),
}));

import {
	useCreateDelivery,
	useCreateSubscription,
	useDeleteSubscription,
	useDynamicValues,
	useResubscribeEventSource,
	useRetryDelivery,
	useRotateWebhookSecret,
	useUpdateEventSource,
} from "./events";

describe("events service", () => {
	beforeEach(() => {
		mockUseQuery.mockReset();
		mockUseQuery.mockReturnValue({ data: undefined });
		mockUseMutation.mockReset();
		mockInvalidateQueries.mockReset();
	});

	it("sends the selected organization with the integration context", () => {
		useDynamicValues(
			"microsoft_graph",
			"list_users",
			"integration-1",
			"organization-1",
			{ user_id: "user-1" },
		);

		expect(mockUseQuery).toHaveBeenCalledWith(
			"post",
			"/api/events/adapters/{adapter_name}/dynamic-values",
			{
				params: { path: { adapter_name: "microsoft_graph" } },
				body: {
					operation: "list_users",
					integration_id: "integration-1",
					organization_id: "organization-1",
					current_config: { user_id: "user-1" },
				},
			},
			{ enabled: true, staleTime: 5 * 60 * 1000 },
		);
	});

	it("wires provider resubscription and refreshes source queries", () => {
		useResubscribeEventSource();

		expect(mockUseMutation).toHaveBeenCalledWith(
			"post",
			"/api/events/sources/{source_id}/resubscribe",
			expect.objectContaining({ onSuccess: expect.any(Function) }),
		);
		const options = mockUseMutation.mock.calls[0]![2];
		options.onSuccess(undefined, {
			params: { path: { source_id: "source-1" } },
		});
		expect(mockInvalidateQueries).toHaveBeenCalledTimes(2);
	});

	it("wires signing-secret rotation and refreshes source queries", () => {
		useRotateWebhookSecret();

		expect(mockUseMutation).toHaveBeenCalledWith(
			"post",
			"/api/events/sources/{source_id}/rotate-secret",
			expect.objectContaining({ onSuccess: expect.any(Function) }),
		);
		const options = mockUseMutation.mock.calls[0]![2];
		options.onSuccess(undefined, {
			params: { path: { source_id: "source-1" } },
		});
		expect(mockInvalidateQueries).toHaveBeenCalledWith({
			queryKey: [
				"get",
				"/api/events/sources/{source_id}",
				{ params: { path: { source_id: "source-1" } } },
			],
		});
	});

	it("refreshes the source and the list after a source update", () => {
		useUpdateEventSource();
		mockUseMutation.mock.calls[0]![2].onSuccess(undefined, {
			params: { path: { source_id: "source-1" } },
		});

		expect(mockInvalidateQueries.mock.calls).toEqual([
			[{ queryKey: ["get", "/api/events/sources"] }],
			[
				{
					queryKey: [
						"get",
						"/api/events/sources/{source_id}",
						{ params: { path: { source_id: "source-1" } } },
					],
				},
			],
		]);
	});

	it.each([
		["creating", useCreateSubscription],
		["deleting", useDeleteSubscription],
	])(
		"refreshes subscriptions and their count after %s one",
		(_action, useSubscriptionMutation) => {
			useSubscriptionMutation();
			mockUseMutation.mock.calls[0]![2].onSuccess(undefined, {
				params: { path: { source_id: "source-1" } },
			});

			const path = { params: { path: { source_id: "source-1" } } };
			expect(
				mockInvalidateQueries.mock.calls.map(([arg]) => arg.queryKey),
			).toEqual([
				[
					"get",
					"/api/events/sources/{source_id}/subscriptions",
					path,
				],
				["get", "/api/events/sources"],
				["get", "/api/events/sources/{source_id}", path],
			]);
		},
	);

	it.each([
		["retrying", useRetryDelivery],
		["creating", useCreateDelivery],
	])(
		"refreshes deliveries and events after %s a delivery",
		(_action, useDeliveryMutation) => {
			useDeliveryMutation();
			mockUseMutation.mock.calls[0]![2].onSuccess();

			const refreshed = (path: string) =>
				mockInvalidateQueries.mock.calls.some(([{ predicate }]) =>
					predicate({ queryKey: ["get", path] }),
				);
			expect(refreshed("/api/events/{event_id}/deliveries")).toBe(true);
			expect(refreshed("/api/events/sources/{source_id}/events")).toBe(
				true,
			);
			expect(refreshed("/api/workflows")).toBe(false);
		},
	);
});
