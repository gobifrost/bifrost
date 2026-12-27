import type { components, operations } from "@/lib/v1";
import { $api } from "@/lib/api-client";

export type ExploreReportName =
	operations["explore_report_api_reports_explore__report__get"]["parameters"]["path"]["report"];
export type ExploreReportQuery = NonNullable<
	operations["explore_report_api_reports_explore__report__get"]["parameters"]["query"]
>;
export type UsageBreakdown = components["schemas"]["UsageBreakdown"];
export type ReportRow = components["schemas"]["ReportRow"];

/** Fetch one consistently scoped, paginated reporting breakdown. */
export function useExploreReport(
	report: ExploreReportName,
	query: ExploreReportQuery,
	enabled = true,
) {
	return $api.useQuery(
		"get",
		"/api/reports/explore/{report}",
		{ params: { path: { report }, query } },
		{
			enabled:
				enabled &&
				((!!query.start_date && !!query.end_date) ||
					(report === "activity" && !!query.inactive_days)),
		},
	);
}
