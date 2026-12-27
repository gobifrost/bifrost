/**
 * React Query hooks for applications management
 *
 * Handles CRUD operations for App Builder applications.
 */

import { useQueryClient } from "@tanstack/react-query";
import { $api, apiClient } from "@/lib/api-client";
import { toast } from "sonner";
import type { components } from "@/lib/v1";

// Re-export types from OpenAPI spec
export type ApplicationPublic = components["schemas"]["ApplicationPublic"];
export type ApplicationSdkUpdateBatchResponse =
	components["schemas"]["ApplicationSdkUpdateBatchResponse"];

/** Helper to extract error message from API error response */
function getErrorMessage(error: unknown, fallback: string): string {
	if (typeof error === "object" && error) {
		const errObj = error as Record<string, unknown>;
		// Check for message
		if ("message" in errObj && typeof errObj.message === "string") {
			return errObj.message;
		}
		// Check for FastAPI detail format
		if ("detail" in errObj) {
			const detail = errObj.detail;
			if (typeof detail === "string") {
				return detail;
			}
			// FastAPI validation errors come as array of objects
			if (Array.isArray(detail)) {
				return detail
					.map((d) => {
						if (typeof d === "object" && d && "msg" in d) {
							const loc =
								"loc" in d && Array.isArray(d.loc)
									? d.loc.join(".")
									: "";
							return loc ? `${loc}: ${d.msg}` : String(d.msg);
						}
						return JSON.stringify(d);
					})
					.join("; ");
			}
			return JSON.stringify(detail);
		}
	}
	return fallback;
}

// =============================================================================
// Application Hooks
// =============================================================================

/**
 * Hook to fetch all applications
 */
export function useApplications(scope?: string) {
	return $api.useQuery(
		"get",
		"/api/applications",
		scope ? { params: { query: { scope } } } : undefined,
	);
}

/**
 * Hook to fetch a single application by slug (globally unique)
 */
export function useApplication(slug: string | undefined) {
	return $api.useQuery(
		"get",
		"/api/applications/{application_ref}",
		{
			params: {
				path: { application_ref: slug ?? "" },
			},
		},
		{ enabled: !!slug, staleTime: 60_000 },
	);
}

/**
 * Hook to create a new application
 */
export function useCreateApplication({
	errorToast = true,
}: { errorToast?: boolean } = {}) {
	const queryClient = useQueryClient();

	return $api.useMutation("post", "/api/applications", {
		onSuccess: (data) => {
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/applications"],
			});
			toast.success("Application created", {
				description: `Application "${data.name}" has been created`,
			});
		},
		onError: (error) => {
			if (!errorToast) return;
			toast.error("Failed to create application", {
				description: getErrorMessage(error, "Unknown error"),
			});
		},
	});
}

/**
 * Hook to update application metadata
 */
export function useUpdateApplication({
	errorToast = true,
}: { errorToast?: boolean } = {}) {
	const queryClient = useQueryClient();

	return $api.useMutation("patch", "/api/applications/{application_ref}", {
		onSuccess: (data) => {
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/applications"],
			});
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/applications/{application_ref}"],
			});
			toast.success("Application updated", {
				description: `Application "${data.name}" has been updated`,
			});
		},
		onError: (error) => {
			if (!errorToast) return;
			toast.error("Failed to update application", {
				description: getErrorMessage(error, "Unknown error"),
			});
		},
	});
}

/**
 * Hook to repoint an application's source directory (repo_path).
 */
export function useReplaceApplication({
	toastNotifications = true,
}: { toastNotifications?: boolean } = {}) {
	const queryClient = useQueryClient();

	return $api.useMutation("post", "/api/applications/{app_id}/replace", {
		onSuccess: (data) => {
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/applications"],
			});
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/applications/{application_ref}"],
			});
			if (!toastNotifications) return;
			toast.success("Path replaced", {
				description: `"${data.name}" now points to ${data.repo_path}`,
			});
		},
		onError: (error) => {
			if (!toastNotifications) return;
			toast.error("Failed to replace path", {
				description: getErrorMessage(error, "Unknown error"),
			});
		},
	});
}

/**
 * Hook to validate an application's source files.
 */
export function useValidateApplication() {
	return $api.useMutation("post", "/api/applications/{app_id}/validate");
}

/**
 * Hook to delete an application
 */
export function useDeleteApplication({
	errorToast = true,
}: { errorToast?: boolean } = {}) {
	const queryClient = useQueryClient();

	return $api.useMutation("delete", "/api/applications/{application_ref}", {
		onSuccess: () => {
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/applications"],
			});
			toast.success("Application deleted");
		},
		onError: (error) => {
			if (!errorToast) return;
			toast.error("Failed to delete application", {
				description: getErrorMessage(error, "Unknown error"),
			});
		},
	});
}

/**
 * Queue application publishing. Live progress and the terminal result are
 * delivered by the existing notification WebSocket channel.
 */
export function usePublishApplication(options?: { errorToast?: boolean }) {
	return $api.useMutation("post", "/api/applications/{app_id}/publish", {
		onSuccess: (operation) => {
			toast.success(
				operation.reused
					? "Following existing application publish"
					: "Application publish queued",
				{
					description: operation.notification_id
						? "Progress will appear in notifications."
						: `Track durable job ${operation.job_id}.`,
				},
			);
		},
		onError: (error) => {
			if (options?.errorToast === false) return;
			toast.error("Failed to queue application publish", {
				description: getErrorMessage(error, "Unknown error"),
			});
		},
	});
}

/**
 * Queue an SDK rebuild for one retained-source application. Progress and
 * terminal state arrive through platform-job notification WebSocket updates.
 */
export function useUpdateApplicationSdk(options?: { errorToast?: boolean }) {
	return $api.useMutation("post", "/api/applications/{app_id}/sdk/update", {
		onSuccess: (operation) => {
			toast.success(
				operation.reused
					? "Following existing SDK update"
					: "SDK update queued",
				{
					description: operation.notification_id
						? "Progress will appear in notifications."
						: `Track durable job ${operation.job_id}.`,
				},
			);
		},
		onError: (error) => {
			if (options?.errorToast === false) return;
			toast.error("Failed to queue SDK update", {
				description: getErrorMessage(error, "Unknown error"),
			});
		},
	});
}

// =============================================================================
// Imperative API Functions (for use outside React components)
// =============================================================================

/**
 * Queue SDK updates for selected applications (imperative).
 */
export async function batchUpdateApplicationSdks(
	applicationIds?: string[],
): Promise<ApplicationSdkUpdateBatchResponse> {
	const { data, error } = await apiClient.POST(
		"/api/applications/sdk/update",
		{
			body: { application_ids: applicationIds ?? null },
		},
	);
	if (error) {
		throw new Error(
			getErrorMessage(error, "Failed to queue SDK updates"),
		);
	}
	return data;
}
