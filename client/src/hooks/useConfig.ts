/**
 * React Query hooks for config management
 * Uses openapi-react-query pattern with $api for type-safe queries and mutations
 */

import { useQueryClient } from "@tanstack/react-query";
import { $api } from "@/lib/api-client";
import { toast } from "sonner";

/**
 * Hook to fetch all configs with optional organization filtering
 * @param filterScope - Filter scope: undefined = all, null = global only, string = org UUID
 *
 * The scope query param controls filtering:
 * - Omitted (undefined): show all configs (superusers) / user's org + global (org users)
 * - "global": show only global configs (org_id IS NULL)
 * - UUID string: show that org's configs + global configs
 */
export function useConfigs(filterScope?: string | null) {
	// Build query params - scope is the new filter parameter
	const queryParams: Record<string, string | undefined> = {};
	if (filterScope === null) {
		// null means "global only"
		queryParams.scope = "global";
	} else if (filterScope !== undefined) {
		// UUID string means specific org
		queryParams.scope = filterScope;
	}
	// undefined = don't send scope (show all)

	return $api.useQuery("get", "/api/config", {
		params: {
			query:
				Object.keys(queryParams).length > 0 ? queryParams : undefined,
		} as { query?: { scope?: string } },
	});
}

function showConfigError(title: string, error: unknown) {
	const errorMessage =
		typeof error === "object" && error && "detail" in error
			? String((error as Record<string, unknown>)["detail"])
			: "Unknown error";
	toast.error(title, { description: errorMessage });
}

function configSaved(
	queryClient: ReturnType<typeof useQueryClient>,
	key: string | null | undefined,
) {
	queryClient.invalidateQueries({ queryKey: ["get", "/api/config"] });
	toast.success("Configuration saved", {
		description: `Config key "${key}" has been updated`,
	});
}

export function useSetConfig({
	showErrorToast = true,
}: { showErrorToast?: boolean } = {}) {
	const queryClient = useQueryClient();

	return $api.useMutation("post", "/api/config", {
		onSuccess: (_, variables) =>
			configSaved(queryClient, variables.body.key),
		onError: (error) => {
			if (showErrorToast)
				showConfigError("Failed to save configuration", error);
		},
	});
}

export function useUpdateConfig({
	showErrorToast = true,
}: { showErrorToast?: boolean } = {}) {
	const queryClient = useQueryClient();

	return $api.useMutation("put", "/api/config/{config_id}", {
		onSuccess: (_, variables) =>
			configSaved(queryClient, variables.body.key),
		onError: (error) => {
			if (showErrorToast)
				showConfigError("Failed to save configuration", error);
		},
	});
}

export function useDeleteConfig({
	showErrorToast = true,
}: { showErrorToast?: boolean } = {}) {
	const queryClient = useQueryClient();

	return $api.useMutation("delete", "/api/config/{config_id}", {
		onSuccess: () => {
			queryClient.invalidateQueries({ queryKey: ["get", "/api/config"] });
			toast.success("Configuration deleted");
		},
		onError: (error) => {
			if (showErrorToast)
				showConfigError("Failed to delete configuration", error);
		},
	});
}
