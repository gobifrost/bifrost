import { describe, expect, it } from "vitest";

import { formatChartDateLabel, formatChartDateTick } from "./formatters";

describe("report formatters", () => {
	it("formats chart date labels from the primitive values used by Recharts", () => {
		expect(formatChartDateLabel("2026-07-28T12:00:00")).toBe(
			"July 28th, 2026",
		);
		expect(formatChartDateLabel(new Date(2026, 6, 28).getTime())).toBe(
			"July 28th, 2026",
		);
	});

	it("keeps date-only bucket labels on their calendar day", () => {
		expect(formatChartDateTick("2026-08-10")).toBe("Aug 10");
		expect(formatChartDateLabel("2026-08-10")).toBe("August 10th, 2026");
	});

	it("rejects non-primitive chart labels", () => {
		expect(() => formatChartDateLabel(undefined)).toThrow(
			"Chart date label must be a string or number",
		);
		expect(() => formatChartDateLabel({})).toThrow(
			"Chart date label must be a string or number",
		);
	});
});
