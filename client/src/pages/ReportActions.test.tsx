import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

const { copy, get } = vi.hoisted(() => ({ copy: vi.fn(), get: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ apiClient: { GET: get } }));
vi.mock("@/lib/clipboard", () => ({ copyToClipboard: copy }));

import {
	ReportActions,
	buildReportCli,
	buildReportPython,
	serializeReportCsv,
} from "./ReportActions";

const query = {
	start_date: "2026-12-01",
	end_date: "2026-12-12",
	org_id: "org with space",
	group_by: "resource,model",
	sort: "cost desc",
	include_unknown: true,
	page_size: 50,
} as const;

function page(pageNumber: number, rows: Array<{ name: string }>, totalRows: number) {
	return {
		report: "ai",
		start_date: query.start_date,
		end_date: query.end_date,
		as_of: "2026-12-12T00:00:00Z",
		rows: rows.map((row) => ({
			organization: "Example",
			resource_type: "workflow",
			resource_id: row.name,
			name: row.name,
			unpriced_calls: 0,
			calls: 1,
			input_tokens: 0,
			output_tokens: 0,
			reasoning_tokens: 0,
			cache_read_tokens: 0,
			cache_write_tokens: 0,
			messages: 0,
		})),
		total_rows: totalRows,
		page: pageNumber,
		page_size: 100,
		trends: [],
		coverage: [],
	};
}

describe("ReportActions", () => {
	it("renders safely quoted CLI and Python examples with every filter", () => {
		expect(buildReportCli("ai", query)).toBe(
			"bifrost reports ai --json --start-date '2026-12-01' --end-date '2026-12-12' --org-id 'org with space' --group-by 'resource,model' --sort 'cost desc' --include-unknown --page-size '50'",
		);
		expect(buildReportPython("ai", query)).toContain(
			'org_id="org with space",',
		);
		expect(buildReportPython("ai", query)).toContain("include_unknown=True,");
	});

	it("copies the exact CLI example from the SDK & CLI dialog", async () => {
		const user = userEvent.setup();
		copy.mockResolvedValue(true);
		render(<ReportActions report="ai" query={query} demo={false} />);

		await user.click(screen.getByRole("button", { name: "SDK & CLI" }));
		await user.click(screen.getByRole("button", { name: "Copy CLI" }));

		expect(copy).toHaveBeenCalledWith(buildReportCli("ai", query));
	});

	it("exports every page with the same reporting window and scope", async () => {
		const user = userEvent.setup();
		get
			.mockResolvedValueOnce({ data: page(1, [{ name: "=formula" }], 2) })
			.mockResolvedValueOnce({ data: page(2, [{ name: "second" }], 2) });
		render(<ReportActions report="ai" query={query} demo={false} />);

		await user.click(screen.getByRole("button", { name: "CSV" }));

		await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
		expect(get).toHaveBeenNthCalledWith(1, "/api/reports/explore/{report}", {
			params: {
				path: { report: "ai" },
				query: { ...query, page: 1, page_size: 100 },
			},
		});
		expect(get).toHaveBeenNthCalledWith(2, "/api/reports/explore/{report}", {
			params: {
				path: { report: "ai" },
				query: { ...query, page: 2, page_size: 100 },
			},
		});
	});

	it("escapes spreadsheet formulas and keeps actions inert for example data", async () => {
		expect(serializeReportCsv([["Name"], ["=SUM(A1:A2)"], ["-1"], ["safe"]])).toBe(
			"Name\n'=SUM(A1:A2)\n'-1\nsafe",
		);
		const user = userEvent.setup();
		render(<ReportActions report="ai" query={query} demo />);

		expect(screen.getByRole("button", { name: "SDK & CLI" })).toBeDisabled();
		expect(screen.getByRole("button", { name: "CSV" })).toBeDisabled();
		await user.click(screen.getByRole("button", { name: "CSV" }));
		expect(get).not.toHaveBeenCalled();
	});
});
