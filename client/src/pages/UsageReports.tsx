import { BarChart3, Database, Sparkles, Workflow } from "lucide-react";
import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { OrganizationSelect } from "@/components/forms/OrganizationSelect";
import { ListPageHeader } from "@/components/layout/ListPageHeader";
import {
	PageScrollArea,
	PageWorkspace,
} from "@/components/layout/PageWorkspace";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
	Sheet,
	SheetContent,
	SheetHeader,
	SheetTitle,
	SheetDescription,
} from "@/components/ui/sheet";
import { ArrowUpRight, ChevronRight, Users } from "lucide-react";
import { ReportActions } from "./ReportActions";
import { GLOBAL_TARGET, orgTarget } from "@/lib/authorization";
import { formatBytes } from "@/lib/utils";
import { useAuthorization } from "@/services/authorization";
import {
	useExploreReport,
	type ReportRow,
	type ExploreReportQuery,
	type ExploreReportName,
	type UsageBreakdown,
} from "@/services/exploreReports";
import { generateUsageDemoData } from "./UsageReports.demo";

type Tab = "overview" | "ai" | "storage" | "workflows" | "activity";
type Rank =
	| "cost_desc"
	| "tokens"
	| "bytes_desc"
	| "growth_desc"
	| "last_read_asc"
	| "cpu_desc"
	| "max_cpu_seconds"
	| "max_memory"
	| "max_duration"
	| "uses_desc"
	| "uses_asc"
	| "last_used_asc"
	| "last_used_desc";

const TABS: Array<{ value: Tab; label: string; icon: typeof Sparkles }> = [
	{ value: "overview", label: "Overview", icon: BarChart3 },
	{ value: "ai", label: "AI Spend", icon: Sparkles },
	{ value: "storage", label: "Storage", icon: Database },
	{ value: "workflows", label: "Workflows", icon: Workflow },
	{ value: "activity", label: "Activity", icon: Users },
];

const RANKS: Record<
	Exclude<Tab, "overview">,
	Array<{ value: Rank; label: string }>
> = {
	ai: [
		{ value: "cost_desc", label: "Highest Spend" },
		{ value: "tokens", label: "Most Tokens" },
	],
	storage: [
		{ value: "bytes_desc", label: "Largest" },
		{ value: "growth_desc", label: "Fastest Growth" },
		{ value: "last_read_asc", label: "Oldest Read" },
	],
	workflows: [
		{ value: "cpu_desc", label: "Total CPU" },
		{ value: "max_cpu_seconds", label: "Peak CPU" },
		{ value: "max_memory", label: "Peak Memory" },
		{ value: "max_duration", label: "Longest Duration" },
	],
	activity: [
		{ value: "uses_desc", label: "Most Used" },
		{ value: "uses_asc", label: "Least Used" },
		{ value: "last_used_asc", label: "Oldest Use" },
		{ value: "last_used_desc", label: "Most Recent Use" },
	],
};

type Category = Exclude<Tab, "overview">;
const LABELS = {
	ai: "AI Spend",
	storage: "Logical Storage",
	workflows: "Workflow CPU",
	activity: "App Sessions",
} as const;
const CATEGORIES = Object.keys(LABELS) as Category[];
const color = {
	ai: "bg-primary",
	storage: "bg-blue-500",
	workflows: "bg-amber-500",
	activity: "bg-violet-500",
};
const types: Record<string, string> = {
	app: "App",
	table: "Table",
	file: "Files",
	knowledge_namespace: "Knowledge Store",
	workflow: "Workflow",
	agent: "Agent",
	form: "Form",
	conversation: "Chat",
	archive: "Archive",
	database: "Postgres",
	organization: "Organization",
	ai: "AI",
};
const iso = (date: Date) => date.toISOString().slice(0, 10);
const dayShift = (date: string, n: number) =>
	iso(new Date(Date.parse(date) + 86400000 * n));
const valid = (s: string | null): s is string =>
	!!s &&
	/^\d{4}-\d{2}-\d{2}$/.test(s) &&
	Number.isFinite(Date.parse(s)) &&
	iso(new Date(s)) === s;
const number = (n?: number | null) =>
	n == null ? "—" : n.toLocaleString("en-US", { maximumFractionDigits: 2 });
const money = (n?: number | string | null) =>
	n == null
		? "—"
		: Number(n).toLocaleString("en-US", {
				style: "currency",
				currency: "USD",
				maximumFractionDigits:
					Number(n) > 0 && Number(n) < 0.01 ? 5 : 2,
			});
const bytes = (n?: number | null) =>
	n == null ? "—" : (n < 0 ? "−" : "") + formatBytes(Math.abs(n));
const dateLabel = (d?: string | null, year = false) =>
	d
		? new Date(d).toLocaleDateString("en-US", {
				timeZone: "UTC",
				day: "numeric",
				month: "short",
				year: year ? "numeric" : undefined,
			})
		: "Unknown";
const stamp = (d?: string | null) =>
	d
		? new Date(d).toLocaleString("en-US", {
				timeZone: "UTC",
				dateStyle: "medium",
				timeStyle: "short",
			}) + " UTC"
		: "Unknown";
const seconds = (n?: number | null) => (n == null ? "—" : number(n) + " s");
function range(
	min: number | null | undefined,
	max: number | null | undefined,
	show: (n: number) => string,
) {
	if (min == null || max == null) return "—";
	return min === max ? show(min) : show(min) + " – " + show(max);
}
const total = (category: Category, r?: UsageBreakdown) =>
	({
		ai: r?.ai_cost == null ? null : Number(r.ai_cost),
		storage: r?.size_bytes,
		workflows: r?.cpu_seconds,
		activity: r?.sessions,
	})[category];
const display = (category: Category, value: number | null | undefined) =>
	({ ai: money, storage: bytes, workflows: seconds, activity: number })[
		category
	](value);
const contribution = (category: Category, r: ReportRow) =>
	({
		ai: r.ai_cost == null ? null : Number(r.ai_cost),
		storage: r.size_bytes,
		workflows: r.cpu_seconds,
		activity: r.uses,
	})[category];
function choices(
	label: string,
	value: string,
	items: string[][],
	change: (v: string) => void,
) {
	return (
		<Select value={value} onValueChange={change}>
			<SelectTrigger aria-label={label} className="w-fit max-w-full">
				<SelectValue />
			</SelectTrigger>
			<SelectContent>
				{items.map(([v, title]) => (
					<SelectItem key={v} value={v}>
						{title}
					</SelectItem>
				))}
			</SelectContent>
		</Select>
	);
}

function exampleReports(startDate: string, endDate: string) {
	const data = generateUsageDemoData({
		startDate,
		endDate,
		source: "all",
		orgId: null,
		realOrgs: undefined,
	});
	const base = {
		unpriced_calls: 0,
		reasoning_tokens: 0,
		cache_read_tokens: 0,
		cache_write_tokens: 0,
		messages: 0,
	};
	const orgs = (data.by_organization ?? []).map((o, i) => ({
		...base,
		organization: o.organization_name,
		resource_type: "organization",
		resource_id: o.organization_id,
		name: o.organization_name,
		ai_cost: o.ai_cost,
		calls: o.execution_count,
		input_tokens: o.input_tokens,
		output_tokens: o.output_tokens,
		uses: 520 - i * 78,
		size_bytes: 2 ** 30 * (12 - i),
		cpu_seconds: Math.round(data.summary.total_cpu_seconds / 3),
	}));
	const workflows: ReportRow[] = (data.by_workflow ?? []).map((w, i) => ({
		...base,
		organization: orgs[i % orgs.length]?.name ?? "Sample",
		resource_type: "workflow",
		resource_id: "example-" + i,
		name: w.workflow_name,
		calls: w.execution_count,
		...w,
		uses: w.execution_count,
		min_cpu_seconds: 0.3,
		max_cpu_seconds: 29 + i,
		min_duration_ms: 620,
		max_duration_ms: 72000,
		min_peak_memory_bytes: 12000000,
		max_peak_memory_bytes: w.memory_bytes,
	}));
	const samples: Record<Tab, ReportRow[]> = {
		overview: orgs,
		ai: workflows.map((w, i) => ({
			...w,
			model: i % 2 ? "gpt-5.4" : "claude-sonnet-4-6",
		})),
		workflows,
		storage: orgs.map((o, i) => ({
			...o,
			resource_type: ["file", "table", "knowledge_namespace"][i],
			name: [
				"Ticket Attachments",
				"endpoint_inventory",
				"Support Guides",
			][i],
		})),
		activity: orgs.map((o, i) => ({
			...o,
			resource_type: "app",
			name: ["Service Desk", "Inventory", "Billing"][i],
			users: 14 - i,
		})),
	};
	const create = (report: Tab): UsageBreakdown => ({
		report,
		start_date: startDate,
		end_date: endDate,
		as_of: new Date().toISOString(),
		rows: samples[report],
		total_rows: samples[report].length,
		page: 1,
		page_size: 50,
		trends:
			report === "ai" || report === "overview"
				? (data.trends ?? []).map((p) => ({
						day: p.date,
						value: Number(p.ai_cost),
					}))
				: [],
		ai_cost: data.summary.total_ai_cost,
		cpu_seconds: data.summary.total_cpu_seconds,
		size_bytes: orgs.reduce((s, o) => s + o.size_bytes, 0),
		sessions: orgs.reduce((s, o) => s + o.uses, 0),
		coverage: ["Example data"],
	});
	return {
		overview: create("overview"),
		ai: create("ai"),
		storage: create("storage"),
		workflows: create("workflows"),
		activity: create("activity"),
	};
}

function Trend({
	category,
	report,
	onDay,
}: {
	category: Category;
	report?: UsageBreakdown;
	onDay: (day: string) => void;
}) {
	const [hover, setHover] = useState<string>();
	const points = report?.trends ?? [];
	const peak = points.reduce(
		(best, p) => (!best || p.value > best.value ? p : best),
		points[0],
	);
	const focus = points.find((p) => p.day === hover) ?? peak;
	if (!focus)
		return (
			<p className="py-8 text-sm text-muted-foreground">
				No daily measurements in this period.
			</p>
		);
	const n = report
		? Math.round(
				(Date.parse(report.end_date) - Date.parse(report.start_date)) /
					86400000,
			) + 1
		: 1;
	const byDate = new Map(points.map((p) => [p.day, p]));
	return (
		<div className="min-w-0">
			<div className="flex flex-wrap items-baseline justify-between gap-1">
				<h2 className="text-sm font-semibold">
					Daily {LABELS[category]}
				</h2>
				<span className="text-xs text-muted-foreground">
					{hover ? "" : "Peak · "}
					{dateLabel(focus.day)}{" "}
					<strong className="ml-1 font-medium text-foreground">
						{display(category, focus.value)}
					</strong>
				</span>
			</div>
			<div
				className="relative mt-4 flex h-32 items-end gap-px border-y border-dashed sm:gap-1"
				onMouseLeave={() => setHover(undefined)}
			>
				<div className="pointer-events-none absolute inset-x-0 top-1/2 border-t border-dashed" />
				{Array.from({ length: n }, (_, i) => {
					const day = dayShift(report!.start_date, i),
						point = byDate.get(day);
					if (!point) return <span key={day} className="flex-1" />;
					const label =
						dateLabel(day, true) +
						" · " +
						display(category, point.value);
					return (
						<button
							type="button"
							className="group relative flex h-full min-w-0 flex-1 items-end outline-offset-2"
							aria-label={label}
							title={label}
							key={day}
							onFocus={() => setHover(day)}
							onBlur={() => setHover(undefined)}
							onMouseEnter={() => setHover(day)}
							onClick={() => onDay(day)}
						>
							<span
								className={`w-full rounded-t-sm transition-opacity ${color[category]} ${focus === point ? "opacity-100" : "opacity-50 group-hover:opacity-100"}`}
								style={{
									height:
										Math.max(
											1,
											(point.value /
												Math.max(
													peak.value,
													0.000001,
												)) *
												96,
										) + "%",
								}}
							/>
						</button>
					);
				})}
			</div>
			<div className="mt-2 flex justify-between text-xs text-muted-foreground">
				{Array.from({ length: Math.min(4, n) }, (_, i) => (
					<span key={i}>
						{dateLabel(
							dayShift(
								report!.start_date,
								Math.round(
									(i * (n - 1)) /
										Math.max(1, Math.min(n, 4) - 1),
								),
							),
						)}
					</span>
				))}
			</div>
		</div>
	);
}

function WindowPicker({
	from,
	to,
	apply,
}: {
	from: string;
	to: string;
	apply: (from: string, to: string) => void;
}) {
	const [custom, setCustom] = useState(false);
	const [start, setStart] = useState(from),
		[end, setEnd] = useState(to);
	const [today] = useState(() => iso(new Date()));
	const last = new Date(
		Date.UTC(Number(today.slice(0, 4)), Number(today.slice(5, 7)) - 1, 0),
	);
	const periods = [7, 30, 90].map((d) => [
		d + " Days",
		dayShift(today, 1 - d),
		today,
	]);
	periods.push(["Last Month", iso(last).slice(0, 8) + "01", iso(last)]);
	const selected =
		periods.find((p) => p[1] === from && p[2] === to)?.[0] ?? "Custom";
	const choose = (v: string) => {
		const period = periods.find((p) => p[0] === v);
		setCustom(!period);
		if (period) apply(period[1], period[2]);
		else {
			setStart(from);
			setEnd(to);
		}
	};
	const labels = [...periods.map((p) => p[0]), "Custom"];
	const invalid =
		!valid(start) ||
		!valid(end) ||
		start > end ||
		Date.parse(end) - Date.parse(start) >= 366 * 86400000;
	return (
		<>
			<div className="hidden items-center gap-1 md:flex">
				{labels.map((label) => (
					<Button
						key={label}
						size="sm"
						variant={
							label === (custom ? "Custom" : selected)
								? "secondary"
								: "ghost"
						}
						onClick={() => choose(label)}
					>
						{label}
					</Button>
				))}
			</div>
			<div className="md:hidden">
				{choices(
					"Date Range",
					custom ? "Custom" : selected,
					labels.map((l) => [l, l]),
					choose,
				)}
			</div>
			{custom && (
				<div className="order-last flex w-full flex-wrap items-end gap-3 border-t pt-3">
					<Label className="flex flex-col items-start">
						From
						<Input
							type="date"
							value={start}
							onChange={(e) => setStart(e.target.value)}
						/>
					</Label>
					<Label className="flex flex-col items-start">
						To
						<Input
							type="date"
							value={end}
							onChange={(e) => setEnd(e.target.value)}
						/>
					</Label>
					<Button
						disabled={invalid}
						onClick={() => {
							apply(start, end);
							setCustom(false);
						}}
					>
						Apply
					</Button>
					<Button variant="ghost" onClick={() => setCustom(false)}>
						Cancel
					</Button>
					{invalid && (
						<p role="alert" className="text-sm text-destructive">
							Choose up to 366 days in order.
						</p>
					)}
				</div>
			)}
		</>
	);
}

function columns(tab: Tab, row: ReportRow, kind: string): string[] {
	if (tab === "overview")
		return [
			money(row.ai_cost),
			bytes(row.size_bytes),
			seconds(row.cpu_seconds),
			number(row.uses),
		];
	if (tab === "ai")
		return [
			row.model ?? row.initiator ?? row.provider ?? "All Models",
			number(row.input_tokens + row.output_tokens),
			number(row.calls),
			money(row.ai_cost),
		];
	if (tab === "workflows")
		return [
			range(row.min_cpu_seconds, row.max_cpu_seconds, seconds),
			range(row.min_duration_ms, row.max_duration_ms, (n) =>
				seconds(n / 1000),
			),
			range(row.min_peak_memory_bytes, row.max_peak_memory_bytes, bytes),
			seconds(row.cpu_seconds),
		];
	if (tab === "activity")
		return [
			types[row.resource_type] ?? row.resource_type,
			number(row.users),
			dateLabel(row.last_used, true),
			number(row.uses),
		];
	if (kind === "database")
		return [
			bytes(row.index_bytes),
			dateLabel(row.as_of),
			bytes(row.size_bytes),
		];
	if (kind === "review")
		return [
			row.finding ?? "Unknown",
			number(row.items),
			bytes(row.size_bytes),
		];
	return [
		types[row.resource_type] ?? row.resource_type,
		bytes(row.growth_bytes),
		dateLabel(row.last_read, true),
		bytes(row.size_bytes),
	];
}
function headings(tab: Tab, kind: string) {
	if (tab === "storage" && kind === "database")
		return ["Indexes", "As Of", "Total Size"];
	if (tab === "storage" && kind === "review")
		return ["Finding", "Files", "Size"];
	return {
		overview: ["AI Spend", "Storage", "Workflow CPU", "App Sessions"],
		ai: ["Model", "Tokens", "Calls", "Cost"],
		storage: ["Type", "Growth", "Last Read", "Size"],
		workflows: [
			"CPU Range",
			"Duration Range",
			"Peak Memory Range",
			"Total CPU",
		],
		activity: ["Type", "Users", "Last Used", "Uses"],
	}[tab];
}

function Details({
	row,
	tab,
	query,
	demo,
	close,
}: {
	row: ReportRow;
	tab: Category;
	query: ExploreReportQuery;
	demo: boolean;
	close: () => void;
}) {
	const params: ExploreReportQuery = {
		...query,
		page: 1,
		org_id:
			row.resource_type === "database"
				? undefined
				: (row.organization_id ?? "global"),
		resource_id: row.resource_id ?? undefined,
		model: row.model ?? undefined,
		provider: row.provider ?? undefined,
		initiator_id: row.initiator_id ?? undefined,
		group_by: tab === "ai" ? "resource,model,initiator" : "resource",
	};
	if (tab === "ai") {
		if (row.resource_type === "agent") params.source = "agents";
		if (row.resource_type === "workflow") params.source = "executions";
		if (row.resource_type === "conversation") params.source = "chat";
	}
	if (tab === "activity")
		params.resource_type =
			row.resource_type as ExploreReportQuery["resource_type"];
	if (tab === "storage")
		params.kind =
			(
				{
					table: "tables",
					knowledge_namespace: "knowledge",
					file: "files",
					archive: "archives",
					database: "database",
				} as const
			)[row.resource_type as "table"] ?? query.kind;
	if (row.solution_id) params.solution_id = row.solution_id;
	const detail = useExploreReport(tab, params, !demo && tab === "ai");
	const facts: [string, string][] =
		tab === "ai"
			? [
					["Model", row.model ?? "All Models"],
					["Provider", row.provider ?? "All Providers"],
					["AI Spend", money(row.ai_cost)],
					["Provider Cost", money(row.provider_cost)],
					["Calculated Cost", money(row.calculated_cost)],
					["Unpriced Calls", number(row.unpriced_calls)],
					["Input Tokens", number(row.input_tokens)],
					["Output Tokens", number(row.output_tokens)],
					["Cache Reads", number(row.cache_read_tokens)],
					["Cache Writes", number(row.cache_write_tokens)],
					["Reasoning Tokens", number(row.reasoning_tokens)],
					["Calls", number(row.calls)],
					["Last Used", stamp(row.last_used)],
				]
			: tab === "storage"
				? [
						["Size", bytes(row.size_bytes)],
						["As Of", dateLabel(row.as_of, true)],
						["Daily Average", bytes(row.average_bytes)],
						["Days Observed", number(row.observed_days)],
						["Growth", bytes(row.growth_bytes)],
						["Last Read", stamp(row.last_read)],
						["Last Write", stamp(row.last_write)],
						["Reads", number(row.reads)],
						["Writes", number(row.writes)],
					]
				: tab === "workflows"
					? [
							["Total CPU", seconds(row.cpu_seconds)],
							[
								"CPU Range",
								range(
									row.min_cpu_seconds,
									row.max_cpu_seconds,
									seconds,
								),
							],
							[
								"Duration",
								range(
									row.min_duration_ms,
									row.max_duration_ms,
									(n) => seconds(n / 1000),
								),
							],
							[
								"Peak Memory",
								range(
									row.min_peak_memory_bytes,
									row.max_peak_memory_bytes,
									bytes,
								),
							],
							["Peak Cores", number(row.max_peak_cpu_cores)],
							[
								"Peak Process RSS",
								bytes(row.max_peak_process_rss_bytes),
							],
							["CPU Samples", number(row.measured_cpu)],
							["Memory Samples", number(row.measured_memory)],
							["Duration Samples", number(row.measured_duration)],
							["Failures", number(row.failures ?? 0)],
							["AI Spend", money(row.ai_cost)],
							["Last Used", stamp(row.last_used)],
						]
					: [
							["Uses", number(row.uses)],
							["Users", number(row.users)],
							["Last Used", stamp(row.last_used)],
							["Last Read", stamp(row.last_read)],
							["Last Write", stamp(row.last_write)],
						];
	if (row.resource_type === "knowledge_namespace")
		facts.push(
			["Documents", number(row.documents)],
			["Chunks", number(row.items)],
			["Searches", number(row.searches)],
			["With Matches", number(row.matched)],
			[
				"No Matches",
				row.searches == null || row.matched == null
					? "—"
					: number(row.searches - row.matched),
			],
		);
	else if (row.items != null) facts.push(["Items", number(row.items)]);
	if (row.resource_type === "database") {
		facts.splice(
			0,
			facts.length,
			["Total Size", bytes(row.size_bytes)],
			["Indexes", bytes(row.index_bytes)],
			["As Of", dateLabel(row.as_of, true)],
		);
	}
	if (row.finding) facts.unshift(["Review", row.finding]);
	return (
		<Sheet
			open
			onOpenChange={(open) => {
				if (!open) close();
			}}
		>
			<SheetContent className="gap-0 sm:max-w-lg">
				<SheetHeader>
					<SheetTitle className="break-words">{row.name}</SheetTitle>
					<SheetDescription>
						{row.organization} ·{" "}
						{types[row.resource_type] ?? row.resource_type}
					</SheetDescription>
				</SheetHeader>
				<div className="min-h-0 space-y-6 overflow-auto p-5">
					{tab === "ai" && !demo && (
						<section>
							<h3 className="mb-2 text-sm font-semibold">
								Who Used It
							</h3>
							{detail.error ? (
								<p>Could not load attribution.</p>
							) : (
								detail.data?.rows.map((actor, i) => (
									<div
										className="flex justify-between gap-3 border-b py-2 text-sm"
										key={i}
									>
										<div>
											<div>
												{actor.initiator ?? "Unknown"}
											</div>
											<p className="text-xs text-muted-foreground">
												{actor.name} · {actor.model}{" "}
												{actor.execution_identity &&
												actor.execution_identity !==
													"Unknown"
													? " · Ran as " +
														actor.execution_identity
													: ""}
											</p>
										</div>
										<span className="tabular-nums">
											{money(actor.ai_cost)}
										</span>
									</div>
								))
							)}
						</section>
					)}
					<dl className="divide-y">
						{facts.map(([k, v]) => (
							<div
								className="flex items-baseline justify-between gap-4 py-2 text-sm"
								key={k}
							>
								<dt className="text-muted-foreground">{k}</dt>
								<dd className="text-right font-medium tabular-nums">
									{v}
								</dd>
							</div>
						))}
					</dl>
					{tab === "workflows" && !demo && row.resource_id && (
						<a
							className="text-sm text-primary underline"
							href={
								"/history?workflow_id=" +
								encodeURIComponent(row.resource_id)
							}
						>
							Execution History
						</a>
					)}
					{row.resource_id && (
						<p className="break-all text-xs text-muted-foreground">
							Resource ID · {row.resource_id}
						</p>
					)}
					{!row.finding && (
						<ReportActions
							report={tab}
							query={params}
							demo={demo}
						/>
					)}
				</div>
			</SheetContent>
		</Sheet>
	);
}

function useExamples(demo: boolean, start: string, end: string) {
	return useMemo(
		() => (demo ? exampleReports(start, end) : undefined),
		[start, end, demo],
	);
}

export function UsageReports() {
	const { authorization, canAt, canAnywhere, isPlatformAdmin } =
		useAuthorization();
	const [params, setParams] = useSearchParams();
	const [selected, setSelected] = useState<{
		tab: Category;
		row: ReportRow;
	} | null>(null);
	const raw = params.get("tab");
	const tab: Tab =
		raw === "workflow"
			? "workflows"
			: TABS.some((t) => t.value === raw)
				? (raw as Tab)
				: params.has("ai_source")
					? "ai"
					: "overview";
	const legacy = tab === "workflows" ? "workflow_" : "ai_";
	const [today] = useState(() => iso(new Date()));
	const a = params.get("from") ?? params.get(legacy + "from"),
		b = params.get("to") ?? params.get(legacy + "to");
	const validDates =
		valid(a) &&
		valid(b) &&
		a <= b &&
		Date.parse(b) - Date.parse(a) < 366 * 86400000;
	const from = validDates ? a : dayShift(today, -29),
		to = validDates ? b : today;
	const selectedOrg =
		params.get("org") ?? params.get(legacy + "org") ?? undefined;
	const demo = params.get("demo") === "1" || params.get("ai_demo") === "1";
	const operator = isPlatformAdmin && !selectedOrg && !demo;
	const requestedKind = params.get("kind") ?? "all";
	const kind =
		tab === "storage" &&
		(operator || !["review", "database"].includes(requestedKind))
			? requestedKind
			: "all";
	const review = tab === "storage" && operator && kind === "review";
	const report: ExploreReportName = review ? "reconciliation" : tab;
	const page = Math.max(
		1,
		Number(params.get("page") ?? params.get("workflow_page")) || 1,
	);
	const sort =
		params.get("rank") ??
		(tab === "workflows" ? params.get("workflow_sort") : undefined);
	const pivot = params.get("pivot") ?? "resource,model";
	const source = params.get("source") ?? params.get("ai_source") ?? "all";
	const resource = params.get("resource") ?? "app";
	const observation =
		!demo && tab === "activity" ? params.get("observation") : null;
	const quiet = observation === "quiet" && to === today;
	const base: ExploreReportQuery = {
		start_date: from,
		end_date: to,
		org_id: selectedOrg,
		page_size: 25,
	};
	const queries: Record<Tab, ExploreReportQuery> = {
		overview: { ...base, group_by: "resource" },
		ai: {
			...base,
			group_by: tab === "ai" ? pivot : "resource,model",
			source: (tab === "ai"
				? source
				: "all") as ExploreReportQuery["source"],
			sort: tab === "ai" && sort ? sort : "cost_desc",
		},
		storage: {
			...base,
			group_by: "resource",
			kind:
				tab === "storage" &&
				kind !== "all" &&
				kind !== "review" &&
				(operator || kind !== "database")
					? (kind as ExploreReportQuery["kind"])
					: undefined,
			sort: tab === "storage" && sort ? sort : "bytes_desc",
		},
		workflows: {
			...base,
			group_by: "workflow",
			workflow: params.get("workflow_search") || undefined,
			workflow_id: params.get("workflow_id") || undefined,
			status: params.get("workflow_status") || undefined,
			sort: tab === "workflows" && sort ? sort : "cpu_desc",
		},
		activity: {
			...base,
			...(quiet
				? {
						start_date: undefined,
						end_date: undefined,
						inactive_days:
							Math.round(
								(Date.parse(to) - Date.parse(from)) / 86400000,
							) + 1,
					}
				: {}),
			coverage: observation === "unknown" ? "unknown" : undefined,
			resource_type: (tab === "activity"
				? resource
				: "app") as ExploreReportQuery["resource_type"],
			sort: tab === "activity" && sort ? sort : "uses_desc",
		},
	};
	queries[tab].page = page;
	const live = !demo;
	const period =
		Math.round((Date.parse(to) - Date.parse(from)) / 86400000) + 1;
	const previous = useExploreReport(
		"overview",
		{
			...base,
			start_date: dayShift(from, -period),
			end_date: dayShift(from, -1),
		},
		live && tab === "overview",
	);
	const overview = useExploreReport("overview", queries.overview, live);
	const ai = useExploreReport(
		"ai",
		queries.ai,
		live && (tab === "overview" || tab === "ai"),
	);
	const storage = useExploreReport(
		review ? "reconciliation" : "storage",
		queries.storage,
		live && (tab === "overview" || tab === "storage"),
	);
	const workflows = useExploreReport(
		"workflows",
		queries.workflows,
		live && (tab === "overview" || tab === "workflows"),
	);
	const activity = useExploreReport(
		"activity",
		queries.activity,
		live && (tab === "overview" || tab === "activity"),
	);
	const results = { overview, ai, storage, workflows, activity };
	const example = useExamples(demo, from, to);
	const get = (t: Tab) => example?.[t] ?? results[t].data;
	const data = get(tab),
		summary = get("overview");
	const currentQuery = queries[tab];
	const update = (changes: Record<string, string | null>) => {
		setSelected(null);
		setParams((current) => {
			const next = new URLSearchParams(current);
			next.delete("page");
			next.delete("workflow_page");
			for (const [key, value] of Object.entries(changes)) {
				if (value) next.set(key, value);
				else next.delete(key);
			}
			return next;
		});
	};
	const changeTab = (value: string) =>
		update({ tab: value, rank: null, org: selectedOrg ?? null, from, to });
	const choosePeriod = (start: string, end: string) =>
		update({ from: start, to: end, observation: null });
	const trendTab =
		tab === "overview"
			? (CATEGORIES.find((c) => c === params.get("trend")) ?? "ai")
			: tab;
	const headers = headings(tab, kind);
	const navigateRow = (row: ReportRow) =>
		tab === "overview"
			? update({
					tab: "ai",
					org: row.organization_id ?? "global",
					rank: null,
				})
			: setSelected({ tab, row });
	const names = authorization?.home_organization_id
		? [
				{
					id: authorization.home_organization_id,
					name: "Home Organization",
				},
			]
		: [];
	return (
		<PageWorkspace className="mx-auto w-full max-w-screen-2xl gap-4 lg:overflow-y-auto">
			<ListPageHeader
				title="Reporting"
				actions={
					<div className="flex flex-wrap items-center gap-3">
						<label className="flex items-center gap-2 text-sm text-muted-foreground">
							<Switch
								checked={demo}
								onCheckedChange={(v) =>
									update({
										demo: v ? "1" : null,
										ai_demo: null,
										kind: null,
									})
								}
							/>
							<span className="hidden sm:inline">
								Show example data
							</span>
							<span className="sm:hidden">Examples</span>
						</label>
						<ReportActions
							report={report}
							query={currentQuery}
							demo={demo}
						/>
					</div>
				}
			/>
			<div className="flex shrink-0 flex-wrap items-center gap-3">
				<div className="sm:hidden">
					{choices(
						"Reporting View",
						tab,
						TABS.map((t) => [t.value, t.label]),
						changeTab,
					)}
				</div>
				<WindowPicker from={from} to={to} apply={choosePeriod} />
				<span className="order-last w-full text-xs text-muted-foreground lg:order-none lg:w-auto">
					{dateLabel(from, from.slice(0, 4) !== to.slice(0, 4))} –{" "}
					{dateLabel(to, true)} · UTC
					{to === today ? " · Today is partial" : ""}
				</span>
				<div className="ml-auto min-w-0 max-w-full">
					<OrganizationSelect
						value={selectedOrg === "global" ? null : selectedOrg}
						onChange={(v) =>
							update({
								org: v === undefined ? null : (v ?? "global"),
								workflow_org: null,
								ai_org: null,
								kind: null,
							})
						}
						showAll
						showGlobal={canAt("metrics.read", GLOBAL_TARGET)}
						loadOrganizations={canAnywhere("organizations.read")}
						knownOrganizations={names}
						filterOrganizations={(org) =>
							canAt("metrics.read", orgTarget(org.id))
						}
						placeholder="All Organizations"
					/>
				</div>
			</div>
			<Tabs
				value={tab}
				onValueChange={changeTab}
				className="hidden min-w-0 shrink-0 overflow-auto sm:flex"
			>
				<TabsList aria-label="Reporting views" className="w-max">
					{TABS.map(({ value, label, icon: Icon }) => (
						<TabsTrigger
							key={value}
							value={value}
							className="gap-1.5"
						>
							<Icon className="size-4" />
							{label}
						</TabsTrigger>
					))}
				</TabsList>
			</Tabs>
			{demo && (
				<Alert>
					<AlertDescription>
						Example data is shown for layout exploration only. Turn
						it off to see live measurements.
					</AlertDescription>
				</Alert>
			)}
			{results[tab].error && !demo ? (
				<Alert variant="destructive">
					<AlertDescription>
						Could not load this report.
						<Button
							size="sm"
							variant="outline"
							onClick={() => void results[tab].refetch()}
						>
							Retry
						</Button>
					</AlertDescription>
				</Alert>
			) : (
				<>
					{tab === "overview" && (
						<>
							<section
								aria-label="Usage totals"
								className="grid shrink-0 grid-cols-2 border-y md:grid-cols-4 md:divide-x"
							>
								{CATEGORIES.map((c) => {
									const value = total(c, summary),
										before = total(c, previous.data);
									const delta =
										value != null &&
										before != null &&
										before > 0
											? ((value - before) * 100) / before
											: null;
									const Icon = TABS.find(
										(t) => t.value === c,
									)!.icon;
									return (
										<button
											type="button"
											key={c}
											onClick={() => changeTab(c)}
											className="group min-w-0 space-y-1 p-3 text-left hover:bg-muted/50 max-md:odd:border-r lg:px-5"
										>
											<span className="flex items-center gap-2 text-sm text-muted-foreground">
												<Icon className="size-4" />
												{LABELS[c]}
												<ArrowUpRight className="ml-auto size-4 opacity-50 group-hover:opacity-100" />
											</span>
											<span className="block text-xl font-semibold tracking-tight tabular-nums lg:text-2xl">
												{display(c, value)}
											</span>
											{!demo && delta != null && (
												<span className="block text-xs text-muted-foreground">
													{delta > 0 ? "+" : ""}
													{number(delta)}% vs. prior{" "}
													{period} days
												</span>
											)}
										</button>
									);
								})}
							</section>
							<div className="grid shrink-0 gap-6 border-b pb-4 lg:grid-cols-[1.25fr_1fr]">
								<div className="min-w-0 space-y-3">
									<div className="flex justify-between gap-2">
										{choices(
											"Trend",
											trendTab,
											CATEGORIES.map((c) => [
												c,
												LABELS[c],
											]),
											(v) => update({ trend: v }),
										)}
										<span className="self-center text-xs text-muted-foreground">
											Select a day to investigate
										</span>
									</div>
									<Trend
										category={trendTab}
										report={get(trendTab)}
										onDay={(d) =>
											update({
												from: d,
												to: d,
												tab: trendTab,
												rank: null,
											})
										}
									/>
								</div>
								<section
									aria-label="Hotspots"
									className="min-w-0 lg:border-l lg:pl-6"
								>
									<div className="flex items-center justify-between pb-1">
										<h2 className="font-semibold">
											Hotspots
										</h2>
										<span className="text-xs text-muted-foreground">
											Top Contributor by Category
										</span>
									</div>
									{CATEGORIES.map((c) => {
										const r = get(c)?.rows[0],
											denom = total(c, summary),
											value = r && contribution(c, r);
										return (
											<button
												type="button"
												key={c}
												disabled={!r}
												onClick={() =>
													r &&
													setSelected({
														tab: c,
														row: r,
													})
												}
												className="flex w-full items-center gap-3 border-b py-2 text-left text-sm last:border-0 hover:bg-muted/40"
											>
												<span
													className={`size-2 shrink-0 rounded-full ${color[c]}`}
												/>
												<span className="min-w-0 flex-1">
													<span className="block truncate font-medium">
														{r?.name ??
															(results[c]
																.isLoading
																? "Loading…"
																: "No observations")}
													</span>
													<span className="block truncate text-xs text-muted-foreground">
														{LABELS[c]}
														{r &&
															" · " +
																r.organization}
													</span>
												</span>
												<span className="text-right font-medium tabular-nums">
													{display(c, value)}
													{denom && value != null ? (
														<span className="block text-xs text-muted-foreground">
															{Math.round(
																(value * 100) /
																	denom,
															)}
															%
														</span>
													) : null}
												</span>
												<ChevronRight className="size-4 text-muted-foreground" />
											</button>
										);
									})}
								</section>
							</div>
						</>
					)}
					<section
						aria-label="Ranking"
						className="flex min-h-40 flex-col gap-3"
					>
						<div className="flex shrink-0 flex-wrap items-center gap-2">
							<h2 className="mr-auto text-base font-semibold">
								{tab === "overview"
									? "Usage by Organization"
									: review
										? "Scope Review"
										: kind === "database"
											? "Postgres Table Sizes"
											: tab === "activity" &&
												  resource !== "app"
												? "Resource Activity"
												: LABELS[tab] + " Ranking"}
							</h2>
							{tab === "ai" && (
								<>
									{choices(
										"Source",
										source,
										[
											["all", "All Sources"],
											["agents", "Agents"],
											["executions", "Workflows"],
											["chat", "Chat"],
										],
										(v) =>
											update({ source: v, pivot: null }),
									)}
									{choices(
										"Group By",
										pivot,
										[
											[
												"resource,model",
												"Resource + Model",
											],
											["model", "Model"],
											["initiator", "Initiator"],
											["agent,model", "Agent + Model"],
											["workflow", "Workflow"],
											["conversation", "Conversation"],
											["source", "Source"],
											["organization", "Organization"],
										],
										(v) =>
											update({
												pivot: v,
												source: null,
												ai_source: null,
											}),
									)}
								</>
							)}
							{tab === "storage" &&
								choices(
									"Storage Type",
									kind,
									[
										["all", "All Storage"],
										["tables", "Tables"],
										["files", "Files"],
										["knowledge", "Knowledge Store"],
										["archives", "Archives"],
										...(operator
											? [
													["database", "Postgres"],
													["review", "Scope Review"],
												]
											: []),
									],
									(v) => update({ kind: v, rank: null }),
								)}
							{tab === "activity" &&
								choices(
									"Resource Type",
									resource,
									[
										["app", "Apps"],
										["table", "Tables"],
										[
											"knowledge_namespace",
											"Knowledge Store",
										],
										["file", "Files"],
										["agent", "Agents"],
										["workflow", "Workflows"],
										["form", "Forms"],
									],
									(v) => update({ resource: v }),
								)}
							{tab === "activity" &&
								!demo &&
								choices(
									"Last Used",
									quiet
										? "quiet"
										: observation === "unknown"
											? "unknown"
											: "all",
									[
										["all", "All Activity"],
										...(to === today
											? [["quiet", "Before This Period"]]
											: []),
										["unknown", "Unknown Last Use"],
									],
									(v) =>
										update({
											observation: v === "all" ? null : v,
										}),
								)}
							{tab === "workflows" && (
								<>
									<Input
										aria-label="Workflow Search"
										className="w-44"
										type="search"
										placeholder="Find a workflow"
										value={
											params.get("workflow_search") ?? ""
										}
										onChange={(e) =>
											update({
												workflow_search: e.target.value,
												workflow_id: null,
											})
										}
									/>
									{choices(
										"Status",
										params.get("workflow_status") ?? "all",
										[
											["all", "All Statuses"],
											...[
												"Success",
												"Failed",
												"Cancelled",
												"Timeout",
												"CompletedWithErrors",
												"Stuck",
											].map((s) => [s, s]),
										],
										(v) =>
											update({
												workflow_status:
													v === "all" ? null : v,
											}),
									)}
								</>
							)}
							{tab !== "overview" &&
								!review &&
								kind !== "database" &&
								choices(
									"Sort By",
									sort ?? RANKS[tab][0].value,
									RANKS[tab].map((r) => [r.value, r.label]),
									(v) => update({ rank: v }),
								)}
						</div>
						{data?.coverage?.some(
							(note) => !note.startsWith("Today"),
						) &&
							!demo && (
								<p className="text-xs text-muted-foreground">
									{data.coverage
										.filter(
											(note) => !note.startsWith("Today"),
										)
										.join(" ")}
								</p>
							)}
						<PageScrollArea className="max-h-[65dvh] overflow-auto rounded-md border lg:max-h-full lg:flex-initial">
							<table className="w-full text-left text-sm tabular-nums">
								<thead className="sticky top-0 z-10 bg-muted text-xs text-muted-foreground">
									<tr>
										<th className="px-4 py-2.5 font-medium">
											{tab === "overview"
												? "Organization"
												: "Resource"}
										</th>
										{headers.map((title, i) => (
											<th
												key={title}
												className={`whitespace-nowrap px-4 py-2.5 text-right font-medium ${i < headers.length - 1 ? "hidden md:table-cell" : ""}`}
											>
												{title}
											</th>
										))}
										<th aria-label="Open" />
									</tr>
								</thead>
								<tbody className="divide-y">
									{data?.rows.map((row, i) => {
										const cells = columns(tab, row, kind);
										return (
											<tr
												key={i}
												className="cursor-pointer hover:bg-muted/50"
												onClick={() => navigateRow(row)}
											>
												<td className="max-w-xs px-4 py-2.5">
													<button
														type="button"
														className="block max-w-full truncate text-left font-medium hover:underline"
													>
														{row.name}
													</button>
													{tab !== "overview" && (
														<span className="block truncate text-xs text-muted-foreground">
															{row.organization}
															{tab === "ai" &&
																" · " +
																	(types[
																		row
																			.resource_type
																	] ?? "AI")}
														</span>
													)}
													<span className="block text-xs text-muted-foreground md:hidden">
														{cells
															.slice(0, -1)
															.map(
																(v, j) =>
																	headers[j] +
																	" " +
																	v,
															)
															.join(" · ")}
													</span>
												</td>
												{cells.map((v, j) => (
													<td
														key={j}
														className={`whitespace-nowrap px-4 py-2.5 text-right ${j < cells.length - 1 ? "hidden md:table-cell" : "font-semibold"}`}
													>
														{v}
													</td>
												))}
												<td className="pr-3">
													<ChevronRight className="size-4 text-muted-foreground" />
												</td>
											</tr>
										);
									})}
								</tbody>
							</table>
							{!data?.rows.length && (
								<p className="py-8 text-center text-sm text-muted-foreground">
									{!demo && results[tab].isLoading
										? "Loading report…"
										: "No measured usage in this scope."}
								</p>
							)}
						</PageScrollArea>
						{data && data.total_rows > data.page_size && (
							<div className="flex shrink-0 items-center justify-end gap-2 text-sm">
								<span>
									{number(data.total_rows)} Results · Page{" "}
									{data.page}
								</span>
								<Button
									size="sm"
									variant="outline"
									disabled={data.page <= 1}
									onClick={() =>
										update({ page: String(data.page - 1) })
									}
								>
									Previous
								</Button>
								<Button
									size="sm"
									variant="outline"
									disabled={
										data.page * data.page_size >=
										data.total_rows
									}
									onClick={() =>
										update({ page: String(data.page + 1) })
									}
								>
									Next
								</Button>
							</div>
						)}
					</section>
				</>
			)}
			{selected && (
				<Details
					{...selected}
					query={queries[selected.tab]}
					demo={demo}
					close={() => setSelected(null)}
				/>
			)}
		</PageWorkspace>
	);
}
