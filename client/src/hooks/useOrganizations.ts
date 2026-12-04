/**
 * React Query hooks for organization management
 * Uses openapi-react-query for type-safe API calls
 */

import { useQueryClient } from "@tanstack/react-query";
import { $api } from "@/lib/api-client";
import { getErrorMessage } from "@/lib/api-error";
import { toast } from "sonner";
import { useMemo } from "react";
import type { components } from "@/lib/v1";

/**
 * Fetch active organizations visible to the current user, optionally including inactive ones
 */
export function useOrganizations(options?: {
	enabled?: boolean;
	includeInactive?: boolean;
}) {
	return $api.useQuery(
		"get",
		"/api/organizations",
		{
			params: {
				query: {
					include_inactive: options?.includeInactive ?? false,
				},
			},
		},
		{ enabled: options?.enabled ?? true },
	);
}

/**
 * Fetch a specific organization by ID
 */
export function useOrganization(orgId: string | undefined) {
	return $api.useQuery(
		"get",
		"/api/organizations/{org_id}",
		{
			params: { path: { org_id: orgId! } },
		},
		{
			enabled: !!orgId,
		},
	);
}

/**
 * Create a new organization
 */
export function useCreateOrganization(options?: { toastOnError?: boolean }) {
	const queryClient = useQueryClient();

	return $api.useMutation("post", "/api/organizations", {
		onSuccess: () => {
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/organizations"],
			});
			toast.success("Organization created", {
				description: "The organization has been successfully created",
			});
		},
		onError: (error) => {
			if (options?.toastOnError !== false) {
				toast.error("Failed to create organization", {
					description: getErrorMessage(
						error,
						"Unknown error occurred",
					),
				});
			}
		},
	});
}

/**
 * Update an existing organization
 */
export function useUpdateOrganization(options?: { toastOnError?: boolean }) {
	const queryClient = useQueryClient();

	return $api.useMutation("patch", "/api/organizations/{org_id}", {
		onSuccess: (_data, variables) => {
			const orgId = variables.params?.path?.org_id;
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/organizations"],
			});
			if (orgId) {
				queryClient.invalidateQueries({
					queryKey: [
						"get",
						"/api/organizations/{org_id}",
						{ params: { path: { org_id: orgId } } },
					],
				});
			}
			toast.success("Organization updated", {
				description: "The organization has been successfully updated",
			});
		},
		onError: (error) => {
			if (options?.toastOnError !== false) {
				toast.error("Failed to update organization", {
					description: getErrorMessage(
						error,
						"Unknown error occurred",
					),
				});
			}
		},
	});
}

/**
 * Add and/or remove tags across several organizations in one request.
 * The server applies every change or none; callers report errors themselves.
 */
export function useBulkUpdateOrganizationTags() {
	const queryClient = useQueryClient();

	return $api.useMutation("patch", "/api/organizations/tags", {
		onSuccess: () => {
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/organizations"],
			});
		},
	});
}

/**
 * Look up an organization by id and return the {id, name, isProvider} triple
 * the ConsumerTab OrgBadge expects.
 */
export function useOrgLookup() {
	const { data: orgs } = useOrganizations();
	return useMemo(() => {
		const byId = new Map<
			string,
			components["schemas"]["OrganizationPublic"]
		>();
		for (const o of orgs ?? []) byId.set(o.id, o);
		return (orgId: string | null | undefined) => {
			if (!orgId)
				return { id: null, name: "Platform", isProvider: false };
			const o = byId.get(orgId);
			return {
				id: orgId,
				name: o?.name ?? orgId,
				isProvider: o?.is_provider ?? false,
			};
		};
	}, [orgs]);
}
