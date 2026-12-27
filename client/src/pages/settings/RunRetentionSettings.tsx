import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Archive, Download, Loader2, Trash2 } from "lucide-react";
import { toast } from "sonner";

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
import { getErrorMessage } from "@/lib/api-error";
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
import {
	RetentionDaysField,
	RetentionRunRow,
	RetentionSaveError,
	ShortenRetentionDialog,
} from "./retention/RetentionParts";
import {
	TERMINAL,
	parseDays,
	useRetentionPolicy,
	type FieldError,
	type RetentionPolicy,
} from "./retention/useRetentionPolicy";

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

const DAYS_INPUT_ID = "run-retention-days";
const FOREVER_SWITCH_ID = "run-retention-forever";
const PAYLOAD_DAYS_INPUT_ID = "run-retention-payload-days";
const ARCHIVE_DAYS_INPUT_ID = "run-retention-archive-days";

/** The settings a draft would save, or why it cannot be saved. */
function validate(
	draft: Draft,
): { settings: RunRetentionSettingsUpdate } | { error: FieldError } {
	const days = draft.forever ? null : parseDays(draft.days);
	if (!draft.forever && (days === null || days < MIN_DAYS || days > MAX_DAYS)) {
		return {
			error: {
				message: `Keep finished runs and events for ${MIN_DAYS}–${MAX_DAYS.toLocaleString()} days.`,
			},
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
		return {
			error: { message: "Archive completed payloads after 1–3,650 days." },
		};
	}
	if (days !== null && payloadDays >= days) {
		return {
			error: { message: "Archive payloads before the run expires." },
		};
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
		return {
			error: { message: "Keep archived payloads for 30–3,650 days, or forever." },
		};
	}
	if (archiveDays !== null && (days === null || archiveDays < days)) {
		return {
			error: { message: "Archived payloads must remain available for the life of the run." },
		};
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

/** Whether an edit keeps runs or archived payloads for less time. */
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

const POLICY: RetentionPolicy<
	Draft,
	RunRetentionSettingsUpdate,
	RunRetentionStatus
> = {
	defaults: {
		days: "30",
		forever: false,
		archivePayloads: false,
		payloadDays: "7",
		followRetention: true,
		archiveDays: "30",
		archiveForever: false,
	},
	load: getRunRetention,
	save: updateRunRetention,
	toDraft: (settings, current) => ({
		// Keep the last typed window while runs are kept forever, so
		// turning "forever" off offers it again.
		days: settings.days === null ? current.days : String(settings.days),
		forever: settings.days === null,
		archivePayloads: settings.payload_days !== null,
		payloadDays:
			settings.payload_days === null
				? current.payloadDays
				: String(settings.payload_days),
		followRetention: settings.archive_follow_retention,
		archiveDays:
			settings.archive_days === null
				? current.archiveDays
				: String(settings.archive_days),
		archiveForever:
			!settings.archive_follow_retention &&
			settings.archive_days === null,
	}),
	validate,
	unchanged: (saved, next) =>
		next.days === saved.days &&
		next.payload_days === saved.payload_days &&
		next.archive_follow_retention === saved.archive_follow_retention &&
		next.archive_days === saved.archive_days,
	shortens: needsPreview,
	previewWarning: async (next) =>
		shortenWarning(await previewRunRetention(next)),
	confirmedFrom: (saved) =>
		saved.days === null ? FOREVER_SWITCH_ID : DAYS_INPUT_ID,
	savedToast: "Run history settings saved",
	startRun: startRunRetention,
	runQueuedToast: "Run history cleanup queued",
	startErrorMessage: (error) =>
		getErrorMessage(error, "Couldn't start the run."),
};

export function RunRetentionSettings() {
	const queryClient = useQueryClient();
	const retention = useRetentionPolicy(
		POLICY,
		() =>
			void queryClient.invalidateQueries({
				queryKey: RUN_RETENTION_DAYS_QUERY_KEY,
			}),
	);
	const { status, draft, disabled, validationError } = retention;
	const [exportDates, setExportDates] = useState({ start: "", end: "" });
	const [exporting, setExporting] = useState(false);
	const [exportError, setExportError] = useState<string | null>(null);
	const [exportJob, setExportJob] = useState<string | null>(null);
	const [exportReady, setExportReady] = useState<string | null>(null);
	const stopExportWatching = useRef<(() => void) | null>(null);

	useEffect(() => () => stopExportWatching.current?.(), []);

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
				{retention.loadError && (
					<SettingsLoadError
						name="run history settings"
						onRetry={retention.retryLoad}
					/>
				)}
				{status && (
					<p className="text-sm text-muted-foreground [overflow-wrap:anywhere]">
						{storedSummary(status.info)}
					</p>
				)}

				<RetentionDaysField
					id={DAYS_INPUT_ID}
					label="Keep finished runs and events (days)"
					help="Counted from when the run finished or the event happened. Changes save when you leave the field."
					min={MIN_DAYS}
					max={MAX_DAYS}
					value={draft.days}
					invalid={validationError !== null}
					disabled={disabled || draft.forever}
					onChange={(days) => retention.editDraft({ days })}
					onLeave={() => void retention.saveDraft(draft)}
				/>
				{validationError && (
					<p role="alert" className="text-sm text-destructive">
						{validationError.message}
					</p>
				)}

				<SettingsToggleRow
					id={FOREVER_SWITCH_ID}
					label="Keep forever"
					description="Finished runs and events are never deleted."
					checked={draft.forever}
					disabled={disabled}
					busy={retention.busy}
					onChange={(forever) => retention.switchDraft({ forever })}
				/>

				<div className="space-y-4 rounded-[var(--bf-radius-surface)] border bg-muted/20 p-4">
					<SettingsToggleRow
						id="run-retention-payload-archive"
						label="Archive completed payloads"
						description="Move completed run inputs, results and context out of the database before the run expires."
						checked={draft.archivePayloads}
						disabled={disabled}
						onChange={(archivePayloads) =>
							retention.switchDraft({ archivePayloads })
						}
					/>
					{draft.archivePayloads && (
						<>
							<RetentionDaysField
								id={PAYLOAD_DAYS_INPUT_ID}
								label="Archive completed payloads after (days)"
								min={1}
								max={MAX_DAYS}
								value={draft.payloadDays}
								disabled={disabled}
								onChange={(payloadDays) =>
									retention.editDraft({ payloadDays })
								}
								onLeave={() => void retention.saveDraft(draft)}
							/>
							<SettingsToggleRow
								id="run-retention-archive-follow"
								label="Expire archives with run history"
								description="Archived payloads disappear when their run retention window ends."
								checked={draft.followRetention}
								disabled={disabled}
								onChange={(followRetention) =>
									retention.switchDraft({ followRetention })
								}
							/>
							{!draft.followRetention && (
								<div className="space-y-4 border-l pl-4">
									<RetentionDaysField
										id={ARCHIVE_DAYS_INPUT_ID}
										label="Keep archived payloads (days)"
										min={MIN_DAYS}
										max={MAX_DAYS}
										value={draft.archiveDays}
										disabled={disabled || draft.archiveForever}
										onChange={(archiveDays) =>
											retention.editDraft({ archiveDays })
										}
										onLeave={() =>
											void retention.saveDraft(draft)
										}
									/>
									<SettingsToggleRow
										id="run-retention-archive-forever"
										label="Keep archived payloads forever"
										description="Archived payloads are never deleted automatically."
										checked={draft.archiveForever}
										disabled={disabled}
										onChange={(archiveForever) =>
											retention.switchDraft({ archiveForever })
										}
									/>
								</div>
							)}
						</>
					)}
				</div>

				{retention.failedSave && (
					<RetentionSaveError
						settingsName="run history settings"
						failed={retention.failedSave}
						onRetry={(edit) => void retention.saveDraft(edit)}
					/>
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

				<RetentionRunRow
					lastRun={
						status &&
						(status.last_run
							? lastRunSummary(status.last_run)
							: "Not run yet.")
					}
					run={retention.run}
					planSummary={(result) =>
						result?.skipped
							? "Runs are kept forever; nothing would be deleted."
							: planSummary(result as unknown as RunRetentionPlan)
					}
					runIcon={Trash2}
					disabled={disabled}
					onStart={(dryRun) => void retention.startRun(dryRun)}
				/>
			</CardContent>

			<ShortenRetentionDialog
				title="Shorten the run history window?"
				warning={retention.confirm?.warning ?? null}
				onCancel={retention.cancelShortening}
				onConfirm={retention.confirmShortening}
				onClosed={retention.restoreFocus}
			/>
		</Card>
	);
}
