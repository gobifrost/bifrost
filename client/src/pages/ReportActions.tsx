import { useMemo, useState } from "react";
import { Check, Code2, Copy, Download } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import { copyToClipboard } from "@/lib/clipboard";
import { apiClient } from "@/lib/api-client";
import type {
	ExploreReportName,
	ExploreReportQuery,
	ReportRow,
} from "@/services/exploreReports";

type QueryValue = Exclude<ExploreReportQuery[keyof ExploreReportQuery], null | undefined>;

interface ReportActionsProps {
	report: ExploreReportName;
	query: ExploreReportQuery;
	demo: boolean;
}

const CSV_COLUMNS: Array<[string, keyof ReportRow]> = [
	["Organization", "organization"],
	["Organization ID", "organization_id"],
	["Resource Type", "resource_type"],
	["Resource ID", "resource_id"],
	["Name", "name"],
	["Solution ID", "solution_id"],
	["Model", "model"],
	["Provider", "provider"],
	["Initiator", "initiator"],
	["Initiator ID", "initiator_id"],
	["Execution Identity", "execution_identity"],
	["AI Cost", "ai_cost"],
	["Provider Cost", "provider_cost"],
	["Calculated Cost", "calculated_cost"],
	["Unpriced Calls", "unpriced_calls"],
	["Calls", "calls"],
	["Input Tokens", "input_tokens"],
	["Output Tokens", "output_tokens"],
	["Reasoning Tokens", "reasoning_tokens"],
	["Cache Read Tokens", "cache_read_tokens"],
	["Cache Write Tokens", "cache_write_tokens"],
	["Messages", "messages"],
	["Uses", "uses"],
	["Users", "users"],
	["Failures", "failures"],
	["CPU Seconds", "cpu_seconds"],
	["Size Bytes", "size_bytes"],
	["Average Bytes", "average_bytes"],
	["Growth Bytes", "growth_bytes"],
	["Observed Days", "observed_days"],
	["Items", "items"],
	["Documents", "documents"],
	["Index Bytes", "index_bytes"],
	["Reads", "reads"],
	["Writes", "writes"],
	["Searches", "searches"],
	["Matched", "matched"],
	["Last Read", "last_read"],
	["Last Write", "last_write"],
	["Last Used", "last_used"],
	["Finding", "finding"],
];

function queryEntries(query: ExploreReportQuery): Array<[string, QueryValue]> {
	return Object.entries(query).filter(
		(entry): entry is [string, QueryValue] => entry[1] !== null && entry[1] !== undefined,
	);
}

function kebabCase(value: string): string {
	return value.replaceAll("_", "-");
}

function shellQuote(value: QueryValue): string {
	return `'${String(value).replaceAll("'", "'\"'\"'")}'`;
}

function pythonLiteral(value: QueryValue): string {
	if (typeof value === "boolean") return value ? "True" : "False";
	return JSON.stringify(value);
}

/** Build the exact CLI invocation for the live query currently on screen. */
export function buildReportCli(report: ExploreReportName, query: ExploreReportQuery): string {
	const flags = queryEntries(query).flatMap(([name, value]) => {
		if (typeof value === "boolean") return value ? [`--${kebabCase(name)}`] : [];
		return [`--${kebabCase(name)}`, shellQuote(value)];
	});
	return ["bifrost", "reports", report, "--json", ...flags].join(" ");
}

/** Build the equivalent workflow-SDK call without hiding active filters. */
export function buildReportPython(report: ExploreReportName, query: ExploreReportQuery): string {
	const args = queryEntries(query)
		.map(([name, value]) => `    ${name}=${pythonLiteral(value)},`)
		.join("\n");
	return `from bifrost import reports\n\nresult = await reports.${report}(\n${args}\n)`;
}

function csvCell(value: unknown): string {
	const text = value == null ? "" : String(value);
	// Spreadsheet applications evaluate formula-looking cells on import.  The
	// apostrophe is deliberate CSV data, not a display-only escape.
	const safe = /^[\t\r\n ]*[=+\-@]/.test(text) ? `'${text}` : text;
	return /[",\r\n]/.test(safe) ? `"${safe.replaceAll('"', '""')}"` : safe;
}

/** Serialize report data as CSV without allowing spreadsheet formula injection. */
export function serializeReportCsv(rows: unknown[][]): string {
	return rows.map((row) => row.map(csvCell).join(",")).join("\n");
}

function downloadCsv(report: ExploreReportName, query: ExploreReportQuery, rows: ReportRow[]) {
	const blob = new Blob(
		[
			serializeReportCsv([
				CSV_COLUMNS.map(([label]) => label),
				...rows.map((row) => CSV_COLUMNS.map(([, key]) => row[key])),
			]),
		],
		{ type: "text/csv;charset=utf-8" },
	);
	const url = URL.createObjectURL(blob);
	const link = document.createElement("a");
	link.href = url;
	link.download = `report-${report}-${query.start_date ?? "all"}-${query.end_date ?? "all"}.csv`;
	link.click();
	URL.revokeObjectURL(url);
}

export function ReportActions({
	report,
	query,
	demo,
}: ReportActionsProps) {
	const [dialogOpen, setDialogOpen] = useState(false);
	const [copyState, setCopyState] = useState<"idle" | "cli" | "python" | "error">("idle");
	const [exporting, setExporting] = useState(false);
	const [exportError, setExportError] = useState<string | null>(null);
	const cli = useMemo(() => buildReportCli(report, query), [report, query]);
	const python = useMemo(() => buildReportPython(report, query), [report, query]);

	async function copyExample(kind: "cli" | "python") {
		setCopyState((await copyToClipboard(kind === "cli" ? cli : python)) ? kind : "error");
	}

	async function exportCsv() {
		if (demo || exporting) return;
		setExporting(true);
		setExportError(null);
		try {
			const rows: ReportRow[] = [];
			for (let page = 1; ; page += 1) {
				const { data, error } = await apiClient.GET("/api/reports/explore/{report}", {
					params: { path: { report }, query: { ...query, page, page_size: 100 } },
				});
				if (error || !data) throw new Error("The report could not be exported.");
				rows.push(...data.rows);
				if (rows.length >= data.total_rows || data.rows.length === 0) break;
			}
			downloadCsv(report, query, rows);
		} catch {
			setExportError("Could not export this report. Try again.");
		} finally {
			setExporting(false);
		}
	}

	return (
		<div className="flex flex-wrap items-center gap-2">
			<Button
				type="button"
				variant="outline"
				size="sm"
				className="min-h-11 sm:min-h-8"
				disabled={demo}
				onClick={() => setDialogOpen(true)}
			>
				<Code2 aria-hidden="true" />
				SDK &amp; CLI
			</Button>
			<Button
				type="button"
				variant="outline"
				size="sm"
				className="min-h-11 sm:min-h-8"
				disabled={demo || exporting}
				onClick={() => void exportCsv()}
			>
				<Download aria-hidden="true" />
				{exporting ? "Exporting…" : "CSV"}
			</Button>
			{exportError ? <p role="alert" className="basis-full text-sm text-destructive">{exportError}</p> : null}

			<Dialog open={demo ? false : dialogOpen} onOpenChange={setDialogOpen}>
				<DialogContent className="max-w-2xl">
					<DialogHeader>
						<DialogTitle>SDK &amp; CLI</DialogTitle>
						<DialogDescription>
							These examples reproduce the current report, date window, scope, and filters.
						</DialogDescription>
					</DialogHeader>
					<Example title="CLI" value={cli} copied={copyState === "cli"} onCopy={() => void copyExample("cli")} />
					<Example title="Python" value={python} copied={copyState === "python"} onCopy={() => void copyExample("python")} />
					{copyState === "error" ? <p role="alert" className="text-sm text-destructive">Could not copy the example. Select and copy it manually.</p> : null}
				</DialogContent>
			</Dialog>
		</div>
	);
}

function Example({
	title,
	value,
	copied,
	onCopy,
}: {
	title: string;
	value: string;
	copied: boolean;
	onCopy: () => void;
}) {
	return (
		<section className="space-y-2">
			<div className="flex items-center justify-between gap-3">
				<h3 className="text-sm font-medium">{title}</h3>
				<Button type="button" variant="outline" size="sm" onClick={onCopy}>
					{copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
					{copied ? "Copied" : `Copy ${title}`}
				</Button>
			</div>
			<pre className="max-h-56 overflow-auto rounded-md border border-border/70 bg-muted/40 p-3 text-xs leading-relaxed whitespace-pre-wrap break-all">{value}</pre>
		</section>
	);
}
