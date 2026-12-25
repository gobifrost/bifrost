import { useEffect, useRef, useState, type MutableRefObject } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Archive, Download, Eye, Loader2, Trash2 } from "lucide-react";
import { toast } from "sonner";

import {
	AlertDialog,
	AlertDialogAction,
	AlertDialogCancel,
	AlertDialogContent,
	AlertDialogDescription,
	AlertDialogFooter,
	AlertDialogHeader,
	AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
	CardTitle,
} from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { SettingsToggleRow } from "@/components/shared/SettingsToggleRow";
import { SettingsLoadError } from "@/components/shared/SettingsLoadError";
import { ApiError, getErrorMessage } from "@/lib/api-error";
import { formatBytes, formatRelativeTime } from "@/lib/utils";
import {
	formatAuditDay,
	formatAuditTime,
} from "@/pages/audit/auditRetentionFormat";
import { watchAuditJob } from "@/services/auditRetention";
import type { PlatformJob } from "@/services/platformJobs";
import {
	RUN_RETENTION_DAYS_QUERY_KEY,
	createRunPayloadExport,
	downloadRunPayloadExport,
	getRunRetention,
	previewRunRetention,
	startRunRetention,
	updateRunRetention,
	type RunRetentionPlan,
	type RunRetentionPreview,
	type RunRetentionSettingsUpdate,
	type RunRetentionStatus,
} from "@/services/runRetention";

const TERMINAL = new Set([
	"succeeded",
	"failed",
	"cancelled",
	"requires_action",
]);

const MIN_DAYS = 30;
const MAX_DAYS = 3650;

type Draft = {
	days: string;
	forever: boolean;
	archivePayloads: boolean;
	payloadDays: string;
	followRetention: boolean;
	archiveDays: string;
	archiveForever: boolean;
};
type FailedSave = {
	edit: Draft;
	action: "save" | "preview";
	message: string;
	/** Network and server errors can be retried; a refused request cannot. */
	retryable: boolean;
};

const DAYS_INPUT_ID = "run-retention-days";
const FOREVER_SWITCH_ID = "run-retention-forever";
const PAYLOAD_DAYS_INPUT_ID = "run-retention-payload-days";
const ARCHIVE_DAYS_INPUT_ID = "run-retention-archive-days";

function failure(
	edit: Draft,
	action: FailedSave["action"],
	error: unknown,
): FailedSave {
	return {
		edit,
		action,
		message: getErrorMessage(error, "Unknown error"),
		retryable: !(
			error instanceof ApiError &&
			error.statusCode !== undefined &&
			error.statusCode < 500
		),
	};
}

/** Focus the control a confirmation came from, once it is enabled again. */
function restoreFocus(pending: MutableRefObject<string | null>) {
	if (!pending.current) return;
	const target = document.getElementById(pending.current);
	if (!target || target.hasAttribute("disabled")) return;
	target.focus();
	pending.current = null;
}

type RunState =
	| { kind: "idle" }
	| { kind: "starting" | "previewing" | "running" }
	| { kind: "planned"; plan: RunRetentionPlan }
	| { kind: "kept-forever" }
	| { kind: "failed"; message: string };

function parseDays(value: string): number | null {
	const days = Number(value);
	return value.trim() && Number.isInteger(days) ? days : null;
}

/** The settings a draft would save, or why it cannot be saved. */
function validate(
	draft: Draft,
): { settings: RunRetentionSettingsUpdate } | { error: string } {
	const days = draft.forever ? null : parseDays(draft.days);
	if (!draft.forever && (days === null || days < MIN_DAYS || days > MAX_DAYS)) {
		return {
			error: `Keep finished runs and events for ${MIN_DAYS}–${MAX_DAYS.toLocaleString()} days.`,
		};
	}
	if (!draft.archivePayloads)
		return {
			settings: {
				days,
				payload_days: null,
				archive_follow_retention: draft.followRetention,
				archive_days: draft.followRetention || draft.archiveForever
					? null
					: parseDays(draft.archiveDays),
			},
		};
	const payloadDays = parseDays(draft.payloadDays);
	if (payloadDays === null || payloadDays < 1 || payloadDays > MAX_DAYS) {
		return { error: "Archive completed payloads after 1–3,650 days." };
	}
	if (days !== null && payloadDays >= days) {
		return { error: "Archive payloads before the run expires." };
	}
	if (draft.followRetention)
		return {
			settings: {
				days,
				payload_days: payloadDays,
				archive_follow_retention: true,
				archive_days: null,
			},
		};
	const archiveDays = draft.archiveForever ? null : parseDays(draft.archiveDays);
	if ((!draft.archiveForever && archiveDays === null) || (archiveDays !== null && (archiveDays < MIN_DAYS || archiveDays > MAX_DAYS))) {
		return { error: "Keep archived payloads for 30–3,650 days, or forever." };
	}
	if (archiveDays !== null && (days === null || archiveDays < days)) {
		return { error: "Archived payloads must remain available for the life of the run." };
	}
	return {
		settings: {
			days,
			payload_days: payloadDays,
			archive_follow_retention: false,
			archive_days: archiveDays,
		},
	};
}

/** The shorter window an edit would save, or null when it keeps runs longer. */
function needsPreview(
	saved: RunRetentionSettingsUpdate,
	next: RunRetentionSettingsUpdate,
): boolean {
	const nextArchiveDays = next.archive_follow_retention ? next.days : next.archive_days ?? null;
	const savedArchiveDays = saved.archive_follow_retention ? saved.days : saved.archive_days ?? null;
	const shortensRuns =
		next.days !== null &&
		(saved.days === null || next.days < saved.days);
	const shortensArchive =
		nextArchiveDays !== null &&
		(savedArchiveDays === null || nextArchiveDays < savedArchiveDays);
	return shortensRuns || shortensArchive;
}

function count(n: number, noun: string): string {
	return `${n.toLocaleString()} ${noun}${n === 1 ? "" : "s"}`;
}

function planParts(plan: RunRetentionPlan): [string, string, string] {
	return [
		count(plan.workflow_runs, "workflow run"),
		count(plan.agent_runs, "agent run"),
		count(plan.events, "event"),
	];
}

function isEmpty(plan: RunRetentionPlan): boolean {
	return plan.workflow_runs + plan.agent_runs + plan.events === 0;
}

function planSummary(plan: RunRetentionPlan): string {
	const payloadsToArchive = plan.payloads_to_archive ?? 0;
	const payloadBytes = plan.payload_bytes ?? 0;
	const archivedPayloadsToExpire = plan.archived_payloads_to_expire ?? 0;
	if (
		isEmpty(plan) &&
		payloadsToArchive === 0 &&
		archivedPayloadsToExpire === 0
	)
		return "Nothing to delete.";
	const [workflowRuns, agentRuns, events] = planParts(plan);
	const parts = [`delete ${workflowRuns}, ${agentRuns} and ${events}`];
	if (payloadsToArchive > 0)
		parts.push(
			`archive ${count(payloadsToArchive, "payload")} (${formatBytes(payloadBytes)})`,
		);
	if (archivedPayloadsToExpire > 0)
		parts.push(
			`expire ${count(archivedPayloadsToExpire, "archived payload")}`,
		);
	if (payloadsToArchive === 0 && archivedPayloadsToExpire === 0)
		return `Would delete ${workflowRuns}, ${agentRuns} and ${events}.`;
	return `Would ${parts.join("; ")}.`;
}

function lastRunSummary(job: PlatformJob): string {
	const when = formatRelativeTime(job.completed_at ?? job.created_at);
	const result = job.result;
	const kind = result?.dry_run ? "Last preview" : "Last run";
	if (job.status !== "succeeded" || !result) {
		return `${kind} ${when} ${job.status}.`;
	}
	// A preview's counts are in the status line right below.
	if (result.dry_run) return `${kind} ${when}.`;
	const moved = Number(result.payloads_archived ?? 0);
	const expired = Number(result.archived_payloads_expired ?? 0);
	const archiveSummary = [
		moved ? ` Archived ${count(moved, "payload")}.` : "",
		expired ? ` Expired ${count(expired, "archived payload")}.` : "",
	].join("");
	if (result.skipped)
		return `${kind} ${when}: skipped, runs are kept forever.${archiveSummary}`;
	const [workflowRuns, agentRuns, events] = planParts({
		workflow_runs: result.workflow_runs_deleted as number,
		agent_runs: result.agent_runs_deleted as number,
		events: result.events_deleted as number,
		payloads_to_archive: 0,
		payload_bytes: 0,
		archived_payloads_to_expire: 0,
	});
	return `${kind} ${when}: deleted ${workflowRuns}, ${agentRuns}, ${events}.${archiveSummary}${result.continues ? " Continues tomorrow." : ""}`;
}

function storedSummary(info: RunRetentionStatus["info"]): string {
	const oldest = info.oldest_finished_run
		? `Oldest kept run: ${formatAuditTime(info.oldest_finished_run)}.`
		: "No finished runs are kept.";
	const rolledUp = info.rolled_up_through
		? `Rolled-up history: ${count(info.rolled_up_runs, "run")} through ${formatAuditDay(info.rolled_up_through)}.`
		: "No rolled-up history yet.";
	return `${oldest} ${rolledUp}`;
}

function shortenWarning(preview: RunRetentionPreview): string {
	const summary = planSummary(preview);
	if (summary === "Nothing to delete.")
		return "Nothing is old enough to delete yet. From now on, finished runs and events older than the selected window are deleted at the daily run.";
	if (!preview.payloads_to_archive && !preview.archived_payloads_to_expire)
		return `${summary.replace(/^Would /, "").replace(/^delete /, "Deletes ").replace(/\.$/, "")} at the next daily run. This can't be undone.`;
	return `${summary.replace(/^Would /, "").replace(/\.$/, "")} at the next daily run. This can't be undone.`;
}

export function RunRetentionSettings() {
	const queryClient = useQueryClient();
	const [status, setStatus] = useState<RunRetentionStatus | null>(null);
	const [draft, setDraft] = useState<Draft>({
		days: "30",
		forever: false,
		archivePayloads: false,
		payloadDays: "7",
		followRetention: true,
		archiveDays: "30",
		archiveForever: false,
	});
	const [loading, setLoading] = useState(true);
	const [loadError, setLoadError] = useState(false);
	const [loadAttempt, setLoadAttempt] = useState(0);
	const [saving, setSaving] = useState(false);
	const [validationError, setValidationError] = useState<string | null>(null);
	const [failedSave, setFailedSave] = useState<FailedSave | null>(null);
	const [confirm, setConfirm] = useState<{
		settings: RunRetentionSettingsUpdate;
		preview: RunRetentionPreview;
	} | null>(null);
	const [exportDates, setExportDates] = useState({ start: "", end: "" });
	const [exporting, setExporting] = useState(false);
	const [exportError, setExportError] = useState<string | null>(null);
	const [exportJob, setExportJob] = useState<string | null>(null);
	const [exportReady, setExportReady] = useState<string | null>(null);
	const [run, setRun] = useState<RunState>({ kind: "idle" });
	const savePending = useRef(false);
	const stopWatching = useRef<(() => void) | null>(null);
	const stopExportWatching = useRef<(() => void) | null>(null);
	// The control to focus after the shorten dialog closes and saving ends.
	const returnFocusTo = useRef<string | null>(null);
	const dialogOpen = confirm !== null;

	const showSaved = (next: RunRetentionStatus) => {
		setStatus(next);
		setDraft((current) => ({
			// Keep the last typed window while runs are kept forever, so
			// turning "forever" off offers it again.
			days:
				next.settings.days === null
					? current.days
					: String(next.settings.days),
			forever: next.settings.days === null,
			archivePayloads: next.settings.payload_days !== null,
			payloadDays:
				next.settings.payload_days === null
					? current.payloadDays
					: String(next.settings.payload_days),
			followRetention: next.settings.archive_follow_retention,
			archiveDays:
				next.settings.archive_days === null
					? current.archiveDays
					: String(next.settings.archive_days),
			archiveForever:
				!next.settings.archive_follow_retention &&
				next.settings.archive_days === null,
		}));
	};

	useEffect(() => {
		let active = true;
		getRunRetention()
			.then((next) => {
				if (active) showSaved(next);
			})
			.catch(() => {
				if (active) setLoadError(true);
			})
			.finally(() => {
				if (active) setLoading(false);
			});
		return () => {
			active = false;
		};
	}, [loadAttempt]);

	useEffect(
		() => () => {
			stopWatching.current?.();
			stopExportWatching.current?.();
		},
		[],
	);

	const commit = async (
		settings: RunRetentionSettingsUpdate,
		edit: Draft,
	) => {
		savePending.current = true;
		setSaving(true);
		try {
			showSaved(await updateRunRetention(settings));
			void queryClient.invalidateQueries({
				queryKey: RUN_RETENTION_DAYS_QUERY_KEY,
			});
			toast.success("Run history settings saved");
		} catch (error) {
			setFailedSave(failure(edit, "save", error));
		} finally {
			savePending.current = false;
			setSaving(false);
		}
	};

	const saveDraft = async (edit: Draft) => {
		if (loading || loadError || !status || savePending.current) return;
		const checked = validate(edit);
		if ("error" in checked) {
			setValidationError(checked.error);
			return;
		}
		setValidationError(null);
		setFailedSave(null);
		const saved = status.settings;
		const next = checked.settings;
		if (
			next.days === saved.days &&
			next.payload_days === saved.payload_days &&
			next.archive_follow_retention === saved.archive_follow_retention &&
			next.archive_days === saved.archive_days
		)
			return;
		if (!needsPreview(saved, next)) {
			await commit(next, edit);
			return;
		}
		savePending.current = true;
		setSaving(true);
		try {
			const preview = await previewRunRetention(next);
			returnFocusTo.current =
				saved.days === null ? FOREVER_SWITCH_ID : DAYS_INPUT_ID;
			setConfirm({ settings: next, preview });
		} catch (error) {
			setFailedSave(failure(edit, "preview", error));
		} finally {
			savePending.current = false;
			setSaving(false);
		}
	};

	const cancelShortening = () => {
		setConfirm(null);
		if (status) showSaved(status);
	};

	const startRun = async (dryRun: boolean) => {
		setRun({ kind: "starting" });
		let jobId: string;
		try {
			jobId = (await startRunRetention(dryRun)).job_id;
		} catch (error) {
			setRun({
				kind: "failed",
				message: getErrorMessage(error, "Couldn't start the run."),
			});
			return;
		}
		if (!dryRun) {
			toast.success("Run history cleanup queued", {
				description: "Progress is available in notifications.",
			});
		}
		setRun({ kind: dryRun ? "previewing" : "running" });
		stopWatching.current?.();
		stopWatching.current = watchAuditJob(jobId, (job) => {
			if (!TERMINAL.has(job.status)) return;
			stopWatching.current?.();
			stopWatching.current = null;
			if (job.status === "succeeded" && dryRun) {
				setRun(
					job.result?.skipped
						? { kind: "kept-forever" }
						: {
								kind: "planned",
								plan: job.result as unknown as RunRetentionPlan,
							},
				);
			} else if (job.status === "succeeded") {
				setRun({ kind: "idle" });
			} else {
				setRun({
					kind: "failed",
					message:
						job.error?.message ??
						`The ${dryRun ? "preview" : "run"} ended ${job.status}.`,
				});
			}
			// Refresh the stored counts and last run. If that read fails the
			// card keeps showing the previous status; the next load corrects it.
			void getRunRetention().then(setStatus, () => undefined);
		});
	};

	const startExport = async () => {
		if (!exportDates.start || !exportDates.end) {
			setExportError("Choose both dates for the archived-payload export.");
			return;
		}
		setExporting(true);
		setExportError(null);
		setExportReady(null);
		try {
			const job = await createRunPayloadExport({
				start_date: exportDates.start,
				end_date: exportDates.end,
			});
			setExportJob(job.id);
			stopExportWatching.current?.();
			stopExportWatching.current = watchAuditJob(job.id, (next) => {
				if (!TERMINAL.has(next.status)) return;
				stopExportWatching.current?.();
				stopExportWatching.current = null;
				setExportJob(null);
				if (next.status === "succeeded") {
					setExportReady(job.id);
					toast.success("Archived payload export is ready");
				} else {
					setExportError(
						next.error?.message ??
							`The export ended ${next.status}.`,
					);
				}
			});
		} catch (error) {
			setExportError(getErrorMessage(error, "Couldn't start the export."));
		} finally {
			setExporting(false);
		}
	};

	const disabled = loading || saving || loadError || dialogOpen;

	useEffect(() => {
		if (!disabled) restoreFocus(returnFocusTo);
	}, [disabled]);
	const busyRun =
		run.kind === "starting" ||
		run.kind === "previewing" ||
		run.kind === "running";
	const editDraft = (change: Partial<Draft>) => {
		setDraft((current) => ({ ...current, ...change }));
		setValidationError(null);
	};

	return (
		<Card>
			<CardHeader>
				<CardTitle>Run history</CardTitle>
				<CardDescription>
					How long finished workflow runs, agent runs and events are
					kept. Older ones are deleted for good at the daily run.
				</CardDescription>
			</CardHeader>
			<CardContent className="space-y-5">
				{loadError && (
					<SettingsLoadError
						name="run history settings"
						onRetry={() => {
							setLoading(true);
							setLoadError(false);
							setLoadAttempt((value) => value + 1);
						}}
					/>
				)}
				{status && (
					<p className="text-sm text-muted-foreground [overflow-wrap:anywhere]">
						{storedSummary(status.info)}
					</p>
				)}

				<div className="space-y-2">
					<Label htmlFor={DAYS_INPUT_ID}>
						Keep finished runs and events (days)
					</Label>
					<Input
						id={DAYS_INPUT_ID}
						type="number"
						min={MIN_DAYS}
						max={MAX_DAYS}
						value={draft.days}
						disabled={disabled || draft.forever}
						onChange={(event) =>
							editDraft({ days: event.target.value })
						}
						onBlur={() => void saveDraft(draft)}
						aria-invalid={validationError !== null}
						aria-describedby="run-retention-days-help"
						className="min-h-11 w-full sm:w-32"
					/>
					<p
						id="run-retention-days-help"
						className="text-xs text-muted-foreground"
					>
						Counted from when the run finished or the event
						happened. Changes save when you leave the field.
					</p>
				</div>
				{validationError && (
					<p role="alert" className="text-sm text-destructive">
						{validationError}
					</p>
				)}

				<SettingsToggleRow
					id={FOREVER_SWITCH_ID}
					label="Keep forever"
					description="Finished runs and events are never deleted."
					checked={draft.forever}
					disabled={disabled}
					busy={loading ? "loading" : saving ? "saving" : undefined}
					onChange={(forever) => {
						const edit = { ...draft, forever };
						setDraft(edit);
						void saveDraft(edit);
					}}
				/>

				<div className="space-y-4 rounded-[var(--bf-radius-surface)] border bg-muted/20 p-4">
					<SettingsToggleRow
						id="run-retention-payload-archive"
						label="Archive completed payloads"
						description="Move completed run inputs, results and context out of the database before the run expires."
						checked={draft.archivePayloads}
						disabled={disabled}
						onChange={(archivePayloads) => {
							const edit = { ...draft, archivePayloads };
							setDraft(edit);
							void saveDraft(edit);
						}}
					/>
					{draft.archivePayloads && (
						<>
							<div className="space-y-2">
								<Label htmlFor={PAYLOAD_DAYS_INPUT_ID}>
									Archive completed payloads after (days)
								</Label>
								<Input
									id={PAYLOAD_DAYS_INPUT_ID}
									type="number"
									min={1}
									max={MAX_DAYS}
									value={draft.payloadDays}
									disabled={disabled}
									onChange={(event) =>
										editDraft({ payloadDays: event.target.value })
									}
									onBlur={() => void saveDraft(draft)}
									className="min-h-11 w-full sm:w-32"
								/>
							</div>
							<SettingsToggleRow
								id="run-retention-archive-follow"
								label="Expire archives with run history"
								description="Archived payloads disappear when their run retention window ends."
								checked={draft.followRetention}
								disabled={disabled}
								onChange={(followRetention) => {
									const edit = { ...draft, followRetention };
									setDraft(edit);
									void saveDraft(edit);
								}}
							/>
							{!draft.followRetention && (
								<div className="space-y-4 border-l pl-4">
									<div className="space-y-2">
										<Label htmlFor={ARCHIVE_DAYS_INPUT_ID}>
											Keep archived payloads (days)
										</Label>
										<Input
											id={ARCHIVE_DAYS_INPUT_ID}
											type="number"
											min={MIN_DAYS}
											max={MAX_DAYS}
											value={draft.archiveDays}
											disabled={disabled || draft.archiveForever}
											onChange={(event) =>
												editDraft({ archiveDays: event.target.value })
											}
											onBlur={() => void saveDraft(draft)}
											className="min-h-11 w-full sm:w-32"
										/>
									</div>
									<SettingsToggleRow
										id="run-retention-archive-forever"
										label="Keep archived payloads forever"
										description="Archived payloads are never deleted automatically."
										checked={draft.archiveForever}
										disabled={disabled}
										onChange={(archiveForever) => {
											const edit = { ...draft, archiveForever };
											setDraft(edit);
											void saveDraft(edit);
										}}
									/>
								</div>
							)}
						</>
					)}
				</div>

				{failedSave && (
					<div role="alert" className="space-y-3">
						<p className="text-sm text-destructive [overflow-wrap:anywhere]">
							{failedSave.action === "save"
								? "Couldn't save run history settings"
								: "Couldn't check what this change deletes"}
							: {failedSave.message}
							{failedSave.retryable &&
								" Your edit is ready to retry."}
						</p>
						{failedSave.retryable && (
							<Button
								type="button"
								variant="outline"
								className="min-h-11"
								onClick={() => void saveDraft(failedSave.edit)}
							>
								Retry save
							</Button>
						)}
					</div>
				)}

				<div className="space-y-3 border-t pt-5">
					<div>
						<h3 className="text-sm font-medium">Export archived payloads</h3>
						<p className="mt-1 text-sm text-muted-foreground">
							Download archived workflow payloads for an inclusive UTC date range.
						</p>
					</div>
					<div className="grid gap-3 sm:grid-cols-2">
						<div className="space-y-2">
							<Label htmlFor="run-payload-export-start">Start date</Label>
							<Input
								id="run-payload-export-start"
								type="date"
								value={exportDates.start}
								max={exportDates.end || undefined}
								disabled={exporting || exportJob !== null}
								onChange={(event) =>
									setExportDates((current) => ({
										...current,
										start: event.target.value,
									}))
								}
								className="min-h-11"
							/>
						</div>
						<div className="space-y-2">
							<Label htmlFor="run-payload-export-end">End date</Label>
							<Input
								id="run-payload-export-end"
								type="date"
								value={exportDates.end}
								min={exportDates.start || undefined}
								disabled={exporting || exportJob !== null}
								onChange={(event) =>
									setExportDates((current) => ({
										...current,
										end: event.target.value,
									}))
								}
								className="min-h-11"
							/>
						</div>
					</div>
					{exportError && (
						<p role="alert" className="text-sm text-destructive">
							{exportError}
						</p>
					)}
					<div className="flex flex-wrap gap-2">
						<Button
							type="button"
							variant="outline"
							className="min-h-11"
							disabled={exporting || exportJob !== null}
							onClick={() => void startExport()}
						>
							{exporting || exportJob ? (
								<Loader2 className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none" />
							) : (
								<Archive className="mr-2 h-4 w-4" />
							)}
							{exportJob ? "Preparing export…" : "Prepare export"}
						</Button>
						{exportReady && (
							<Button
								type="button"
								className="min-h-11"
								onClick={() =>
									void downloadRunPayloadExport(
										exportReady,
										`run-payloads-${exportDates.start}-${exportDates.end}.jsonl.gz`,
									).catch((error: unknown) =>
										setExportError(
											getErrorMessage(error, "Couldn't download the export."),
										),
									)
								}
							>
								<Download className="mr-2 h-4 w-4" />
								Download export
							</Button>
						)}
					</div>
				</div>

				<div className="flex flex-col gap-3 border-t pt-5 sm:flex-row sm:items-center sm:justify-between">
					<div className="min-w-0 space-y-1 text-sm">
						{status && (
							<p className="text-muted-foreground">
								{status.last_run
									? lastRunSummary(status.last_run)
									: "Not run yet."}
							</p>
						)}
						{run.kind === "previewing" && (
							<p role="status" className="text-muted-foreground">
								Preparing preview…
							</p>
						)}
						{run.kind === "planned" && (
							<p role="status">{planSummary(run.plan)}</p>
						)}
						{run.kind === "kept-forever" && (
							<p role="status">
								Runs are kept forever; nothing would be deleted.
							</p>
						)}
						{run.kind === "failed" && (
							<p role="alert" className="text-destructive">
								{run.message}
							</p>
						)}
					</div>
					<div className="flex shrink-0 flex-col gap-2 sm:flex-row">
						<Button
							type="button"
							variant="outline"
							className="min-h-11"
							disabled={disabled || busyRun}
							onClick={() => void startRun(true)}
						>
							{run.kind === "previewing" ? (
								<Loader2 className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none" />
							) : (
								<Eye className="mr-2 h-4 w-4" />
							)}
							Preview
						</Button>
						<Button
							type="button"
							variant="outline"
							className="min-h-11"
							disabled={disabled || busyRun}
							onClick={() => void startRun(false)}
						>
							{run.kind === "running" ? (
								<Loader2 className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none" />
							) : (
								<Trash2 className="mr-2 h-4 w-4" />
							)}
							Run now
						</Button>
					</div>
				</div>
			</CardContent>

			<AlertDialog
				open={dialogOpen}
				onOpenChange={(open) => {
					if (!open) cancelShortening();
				}}
			>
				<AlertDialogContent
					onCloseAutoFocus={(event) => {
						event.preventDefault();
						restoreFocus(returnFocusTo);
					}}
				>
					<AlertDialogHeader>
						<AlertDialogTitle>
							Shorten the run history window?
						</AlertDialogTitle>
						<AlertDialogDescription>
							{confirm && shortenWarning(confirm.preview)}
						</AlertDialogDescription>
					</AlertDialogHeader>
					<AlertDialogFooter>
						<AlertDialogCancel className="min-h-11">
							Cancel
						</AlertDialogCancel>
						<AlertDialogAction
							variant="destructive"
							className="min-h-11"
							onClick={(event) => {
								// Close through state, not Radix, so the close is not a cancel.
								event.preventDefault();
								if (!confirm) return;
								const { settings } = confirm;
								setConfirm(null);
								void commit(settings, draft);
							}}
						>
							Delete and save
						</AlertDialogAction>
					</AlertDialogFooter>
				</AlertDialogContent>
			</AlertDialog>
		</Card>
	);
}
