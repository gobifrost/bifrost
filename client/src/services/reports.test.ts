import { beforeEach, describe, expect, it, vi } from "vitest";

const { useQuery } = vi.hoisted(() => ({ useQuery: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ $api: { useQuery } }));

import {
	useROIByOrganization,
	useROIByWorkflow,
	useROISummary,
	useROITrends,
} from "./reports";

const dates = { start_date: "2026-11-13", end_date: "2026-12-12" };
const lastQuery = () => useQuery.mock.lastCall?.[2].params.query;

beforeEach(() => {
	useQuery.mockReset();
});

describe("ROI report scope", () => {
	it.each([
		["omits the filter for all organizations", undefined, {}],
		["requests global data", null, { scope: "global" }],
		["requests one organization", "org-1", { scope: "org-1" }],
	])("%s", (_name, scope, expected) => {
		useROISummary(dates.start_date, dates.end_date, scope);
		expect(lastQuery()).toEqual({ ...dates, ...expected });

		useROIByWorkflow(dates.start_date, dates.end_date, scope);
		expect(lastQuery()).toEqual({ ...dates, ...expected });

		useROITrends(dates.start_date, dates.end_date, "week", scope);
		expect(lastQuery()).toEqual({
			...dates,
			granularity: "week",
			...expected,
		});
	});

	it("never scopes the organization breakdown", () => {
		useROIByOrganization(dates.start_date, dates.end_date);
		expect(useQuery).toHaveBeenCalledWith(
			"get",
			"/api/reports/roi/by-organization",
			{ params: { query: dates } },
		);
	});
});
