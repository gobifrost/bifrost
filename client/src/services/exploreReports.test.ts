import { describe, expect, it, vi } from "vitest";

const { useQuery } = vi.hoisted(() => ({ useQuery: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ $api: { useQuery } }));

import { useExploreReport } from "./exploreReports";

describe("useExploreReport", () => {
	it("uses the scoped explore endpoint with the selected report filters", () => {
		useExploreReport("storage", {
			start_date: "2026-11-13",
			end_date: "2026-12-12",
			org_id: "org-1",
			kind: "archives",
			sort: "bytes_desc",
		});

		expect(useQuery).toHaveBeenCalledWith(
			"get",
			"/api/reports/explore/{report}",
			{
				params: {
					path: { report: "storage" },
					query: {
						start_date: "2026-11-13",
						end_date: "2026-12-12",
						org_id: "org-1",
						kind: "archives",
						sort: "bytes_desc",
					},
				},
			},
			expect.objectContaining({ enabled: true }),
		);
	});

	it("requests an inactivity window without sending conflicting dates", () => {
		useExploreReport("activity", {
			inactive_days: 90,
			resource_type: "table",
		});
		expect(useQuery).toHaveBeenLastCalledWith(
			"get",
			"/api/reports/explore/{report}",
			{
				params: {
					path: { report: "activity" },
					query: { inactive_days: 90, resource_type: "table" },
				},
			},
			{ enabled: true },
		);
	});

	it("can leave live fetching disabled while example data is shown", () => {
		useExploreReport(
			"overview",
			{ start_date: "2026-11-13", end_date: "2026-12-12" },
			false,
		);

		expect(useQuery).toHaveBeenLastCalledWith(
			"get",
			"/api/reports/explore/{report}",
			expect.anything(),
			expect.objectContaining({ enabled: false }),
		);
	});
});
