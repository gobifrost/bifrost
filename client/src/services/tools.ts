/**
 * Tools Service
 *
 * Provides access to the unified tools endpoint.
 * Returns both system tools and workflow tools.
 */

import { apiClient } from "@/lib/api-client";
import type { components } from "@/lib/v1";

// Re-export types for convenience
export type ToolInfo = components["schemas"]["ToolInfo"];
type ToolsResponse = components["schemas"]["ToolsResponse"];

/**
 * Fetch all available tools
 * @param includeInactive - Include deactivated workflow tools
 */
export async function getTools(
	includeInactive?: boolean,
): Promise<ToolsResponse> {
	const { data, error } = await apiClient.GET("/api/tools", {
		params: { query: includeInactive ? { include_inactive: true } : {} },
	});

	if (error) {
		throw new Error("Failed to fetch tools");
	}

	return data;
}
