/**
 * Tables Service using openapi-react-query pattern
 *
 * All mutations automatically invalidate relevant queries so components
 * reading from useTables() will re-render with fresh data.
 */

import { useQueryClient } from "@tanstack/react-query";
import { $api, apiClient } from "@/lib/api-client";
import { samePathAndBodyExcept } from "@/lib/paginated-query";
import { toast } from "sonner";
import type { components } from "@/lib/v1";

// Re-export types from OpenAPI spec
export type TablePublic = components["schemas"]["TablePublic"];
export type DocumentPublic = components["schemas"]["DocumentPublic"];
export type DocumentQuery = components["schemas"]["DocumentQuery"];
export type TablePolicies = components["schemas"]["TablePolicies"];
export type PolicyValidationResponse =
	components["schemas"]["PolicyValidationResponse"];
export type PolicyValidationError =
	components["schemas"]["PolicyValidationError"];

// Query filter operators (JSON-native, user-friendly)
export type QueryOperator =
	| "eq"
	| "ne"
	| "contains"
	| "starts_with"
	| "ends_with"
	| "gt"
	| "gte"
	| "lt"
	| "lte"
	| "in"
	| "is_null"
	| "has_key";

// Default query values matching API defaults
const DEFAULT_QUERY: DocumentQuery = {
	order_dir: "asc",
	limit: 100,
	offset: 0,
	skip_count: false,
};

// =============================================================================
// Table Hooks
// =============================================================================

/**
 * Hook to fetch all tables (list endpoint — scope is valid here)
 */
export function useTables(scope?: string) {
	const query: { scope?: string } = {};
	if (scope) query.scope = scope;
	return $api.useQuery(
		"get",
		"/api/tables",
		Object.keys(query).length > 0 ? { params: { query } } : undefined,
	);
}

/**
 * Hook to fetch a single table by UUID
 */
export function useTable(tableId: string) {
	return $api.useQuery(
		"get",
		"/api/tables/{table_id}",
		{
			params: {
				path: { table_id: tableId },
			},
		},
		{ enabled: !!tableId },
	);
}

/**
 * Hook to create a new table
 */
export function useCreateTable() {
	const queryClient = useQueryClient();

	return $api.useMutation("post", "/api/tables", {
		onSuccess: (data) => {
			queryClient.invalidateQueries({ queryKey: ["get", "/api/tables"] });
			toast.success("Table created", {
				description: `Table "${data.name}" has been created`,
			});
		},
	});
}

/**
 * Hook to update a table
 */
export function useUpdateTable() {
	const queryClient = useQueryClient();

	return $api.useMutation("patch", "/api/tables/{table_id}", {
		onSuccess: (data) => {
			queryClient.invalidateQueries({ queryKey: ["get", "/api/tables"] });
			toast.success("Table updated", {
				description: `Table "${data.name}" has been updated`,
			});
		},
	});
}

/**
 * Hook to delete a table
 */
export function useDeleteTable() {
	const queryClient = useQueryClient();

	return $api.useMutation("delete", "/api/tables/{table_id}", {
		onSuccess: () => {
			queryClient.invalidateQueries({ queryKey: ["get", "/api/tables"] });
			toast.success("Table deleted");
		},
	});
}

// =============================================================================
// Document Hooks
// =============================================================================

/**
 * Hook to query documents with filtering and pagination
 */
export function useDocuments(
	tableId: string,
	query: Partial<DocumentQuery> = {},
	options: { preservePageData?: boolean } = {},
) {
	const fullQuery: DocumentQuery = { ...DEFAULT_QUERY, ...query };
	const path = { table_id: tableId };

	return $api.useQuery(
		"post",
		"/api/tables/{table_id}/documents/query",
		{
			params: {
				path,
			},
			body: fullQuery,
		},
		{
			enabled: !!tableId,
			placeholderData: options.preservePageData
				? (previousData, previousQuery) =>
						samePathAndBodyExcept(path, fullQuery, previousQuery, [
							"offset",
						])
							? previousData
							: undefined
				: undefined,
		},
	);
}

/**
 * Hook to insert a new document
 */
export function useInsertDocument() {
	const queryClient = useQueryClient();

	return $api.useMutation("post", "/api/tables/{table_id}/documents", {
		onSuccess: () => {
			// Invalidate document queries
			queryClient.invalidateQueries({
				queryKey: ["post", "/api/tables/{table_id}/documents/query"],
			});
			toast.success("Document created", {
				description: "Document has been inserted",
			});
		},
	});
}

/**
 * Hook to update a document
 */
export function useUpdateDocument() {
	const queryClient = useQueryClient();

	return $api.useMutation(
		"patch",
		"/api/tables/{table_id}/documents/{doc_id}",
		{
			onSuccess: () => {
				// Invalidate document queries
				queryClient.invalidateQueries({
					queryKey: [
						"post",
						"/api/tables/{table_id}/documents/query",
					],
				});
				toast.success("Document updated", {
					description: "Document has been updated",
				});
			},
		},
	);
}

/**
 * Hook to delete a document
 */
export function useDeleteDocument() {
	const queryClient = useQueryClient();

	return $api.useMutation(
		"delete",
		"/api/tables/{table_id}/documents/{doc_id}",
		{
			onSuccess: () => {
				// Invalidate document queries
				queryClient.invalidateQueries({
					queryKey: [
						"post",
						"/api/tables/{table_id}/documents/query",
					],
				});
				toast.success("Document deleted", {
					description: "Document has been deleted",
				});
			},
		},
	);
}

// =============================================================================
// Imperative API Functions (for use outside React components)
// =============================================================================

/**
 * Validate a TablePolicies document without persisting it.
 *
 * The endpoint always returns 200 — validation outcome is in the body.
 * Errors come back as `{path, message}` entries; an `ok: true` response
 * has an empty `errors` array. Used by `PolicyEditor` to render
 * server-authoritative semantic errors inline below the parse-error row.
 *
 * The body parameter is `unknown` so the editor can hand the parsed AST
 * straight through without a redundant type narrowing — the server runs
 * the same validator either way and is the source of truth here.
 */
export async function validatePolicies(
	body: TablePolicies | unknown,
	options: { signal?: AbortSignal } = {},
): Promise<PolicyValidationResponse> {
	const { data, error } = await apiClient.POST(
		"/api/tables/policies/validate",
		{
			body: body as TablePolicies,
			signal: options.signal,
		},
	);
	if (error) {
		throw new Error(
			(error as { detail?: string }).detail ||
				"Failed to validate policies",
		);
	}
	return data;
}
