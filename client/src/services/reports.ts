/**
 * Reports API service using openapi-react-query pattern
 *
 * Organization filtering is handled via the `scope` query parameter:
 * - undefined/omit: Return data for all organizations
 * - null/"global": Return only global (platform-level) data
 * - string (UUID): Return data for the specified organization
 */

import { $api } from "@/lib/api-client";
import type { components } from "@/lib/v1";

export type ROISummary = components["schemas"]["ROISummaryResponse"];
export type WorkflowROI = components["schemas"]["WorkflowROIEntry"];
export type ROIByWorkflow = components["schemas"]["ROIByWorkflowResponse"];
export type ROIByOrganization =
	components["schemas"]["ROIByOrganizationResponse"];
export type ROITrends = components["schemas"]["ROITrendsResponse"];

function scopeQuery(scope: string | null | undefined) {
	return scope === undefined ? {} : { scope: scope ?? "global" };
}

/**
 * Hook to fetch ROI summary for a date range.
 *
 * @param startDate - Start date in YYYY-MM-DD format
 * @param endDate - End date in YYYY-MM-DD format
 * @param scope - Optional scope filter (undefined = all, null = global, string = specific org UUID)
 */
export function useROISummary(
	startDate: string,
	endDate: string,
	scope?: string | null,
) {
	return $api.useQuery("get", "/api/reports/roi/summary", {
		params: {
			query: {
				start_date: startDate,
				end_date: endDate,
				...scopeQuery(scope),
			},
		},
	});
}

/**
 * Hook to fetch ROI by workflow for a date range.
 *
 * @param startDate - Start date in YYYY-MM-DD format
 * @param endDate - End date in YYYY-MM-DD format
 * @param scope - Optional scope filter (undefined = all, null = global, string = specific org UUID)
 */
export function useROIByWorkflow(
	startDate: string,
	endDate: string,
	scope?: string | null,
) {
	return $api.useQuery("get", "/api/reports/roi/by-workflow", {
		params: {
			query: {
				start_date: startDate,
				end_date: endDate,
				...scopeQuery(scope),
			},
		},
	});
}

/**
 * Hook to fetch ROI by organization for a date range.
 * This endpoint always returns all organizations (ignores org header).
 */
export function useROIByOrganization(startDate: string, endDate: string) {
	return $api.useQuery("get", "/api/reports/roi/by-organization", {
		params: {
			query: {
				start_date: startDate,
				end_date: endDate,
			},
		},
	});
}

/**
 * Hook to fetch ROI trends over time.
 *
 * @param startDate - Start date in YYYY-MM-DD format
 * @param endDate - End date in YYYY-MM-DD format
 * @param granularity - Time granularity (day, week, month)
 * @param scope - Optional scope filter (undefined = all, null = global, string = specific org UUID)
 */
export function useROITrends(
	startDate: string,
	endDate: string,
	granularity: "day" | "week" | "month" = "day",
	scope?: string | null,
) {
	return $api.useQuery("get", "/api/reports/roi/trends", {
		params: {
			query: {
				start_date: startDate,
				end_date: endDate,
				granularity,
				...scopeQuery(scope),
			},
		},
	});
}
