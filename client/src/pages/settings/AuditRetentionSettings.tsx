import { Archive } from "lucide-react";

import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
	CardTitle,
} from "@/components/ui/card";
import { SettingsToggleRow } from "@/components/shared/SettingsToggleRow";
import { SettingsLoadError } from "@/components/shared/SettingsLoadError";
import {
	formatAuditDay,
	formatAuditTime,
	formatEvents,
} from "@/pages/audit/auditRetentionFormat";
import {
	getAuditRetention,
	previewAuditExpiry,
	runAuditArchive,
	updateAuditRetention,
	type AuditArchivePlan,
	type AuditRetentionSettingsUpdate,
	type AuditRetentionStatus,
} from "@/services/auditRetention";
import type { PlatformJob } from "@/services/platformJobs";
import {
	RetentionDaysField,
	RetentionRunRow,
	RetentionSaveError,
	ShortenRetentionDialog,
} from "./retention/RetentionParts";
import {
	parseDays,
	useRetentionPolicy,
	type FieldError,
	type RetentionPolicy,
} from "./retention/useRetentionPolicy";

type Draft = { hotDays: string; archiveDays: string; forever: boolean };

const ARCHIVE_INPUT_ID = "audit-retention-archive-days";
const FOREVER_SWITCH_ID = "audit-retention-forever";

/** The settings a draft would save, or why it cannot be saved. */
function validate(
	draft: Draft,
): { settings: AuditRetentionSettingsUpdate } | { error: FieldError } {
	const hotDays = parseDays(draft.hotDays);
	if (hotDays === null || hotDays < 1 || hotDays > 3650) {
		return {
			error: {
				field: "hot",
				message: "Keep events in the database for 1–3,650 days.",
			},
		};
	}
	if (draft.forever) {
		return { settings: { hot_days: hotDays, archive_days: null } };
	}
	const archiveDays = parseDays(draft.archiveDays);
	if (archiveDays === null || archiveDays < hotDays) {
		return {
			error: {
				field: "archive",
				message: `Keep archives at least as long as events stay in the database (${hotDays} days), or keep them forever.`,
			},
		};
	}
	return { settings: { hot_days: hotDays, archive_days: archiveDays } };
}

function shortensArchive(
	saved: AuditRetentionSettingsUpdate,
	next: AuditRetentionSettingsUpdate,
): boolean {
	if (next.archive_days === null) return false;
	return (
		saved.archive_days === null || next.archive_days < saved.archive_days
	);
}

function planSummary(plan: AuditArchivePlan): string {
	if (plan.eligible_rows === 0 && plan.expiring_rows === 0) {
		return "Nothing to archive or delete.";
	}
	const first = plan.days[0];
	const last = plan.days[plan.days.length - 1];
	const range = first
		? ` from ${formatAuditDay(first.day)}–${formatAuditDay(last.day)}`
		: "";
	return `Would archive ${formatEvents(plan.eligible_rows)}${range}; would delete ${formatEvents(plan.expiring_rows)}.`;
}

function lastRunSummary(job: PlatformJob): string {
	const when = job.completed_at ?? job.created_at;
	const result = job.result;
	const archived =
		result && !result.dry_run && typeof result.archived_rows === "number"
			? `: archived ${formatEvents(result.archived_rows)}`
			: "";
	const kind = result?.dry_run ? "Last preview" : "Last run";
	return `${kind} ${job.status} ${formatAuditTime(when)}${archived}.`;
}

function storedSummary(info: AuditRetentionStatus["info"]): string {
	const database = info.oldest_in_database
		? `Database holds events since ${formatAuditTime(info.oldest_in_database)}.`
		: "Database holds no events.";
	const archive = info.archived_through
		? `Archive holds ${formatEvents(info.archived_rows)} through ${formatAuditTime(info.archived_through)}.`
		: "Archive is empty.";
	return `${database} ${archive}`;
}

async function expiryWarning(
	next: AuditRetentionSettingsUpdate,
): Promise<string> {
	const preview = await previewAuditExpiry(next.archive_days);
	if (preview.expiring_rows === 0) {
		return `No events are old enough to delete yet. From now on, archived events older than ${next.archive_days} days are deleted at the daily run.`;
	}
	const range =
		preview.expiring_from && preview.expiring_to
			? ` (${formatAuditDay(preview.expiring_from)}–${formatAuditDay(preview.expiring_to)})`
			: "";
	return `This permanently deletes ${formatEvents(preview.expiring_rows)}${range} at the next daily run.`;
}

const POLICY: RetentionPolicy<
	Draft,
	AuditRetentionSettingsUpdate,
	AuditRetentionStatus
> = {
	defaults: { hotDays: "30", archiveDays: "365", forever: false },
	load: getAuditRetention,
	save: updateAuditRetention,
	toDraft: (settings, current) => ({
		hotDays: String(settings.hot_days),
		// Keep the last typed archive window while archives are kept forever,
		// so turning "forever" off offers it again.
		archiveDays:
			settings.archive_days === null
				? current.archiveDays
				: String(settings.archive_days),
		forever: settings.archive_days === null,
	}),
	validate,
	unchanged: (saved, next) =>
		next.hot_days === saved.hot_days &&
		next.archive_days === saved.archive_days,
	shortens: shortensArchive,
	previewWarning: expiryWarning,
	confirmedFrom: (saved) =>
		saved.archive_days === null ? FOREVER_SWITCH_ID : ARCHIVE_INPUT_ID,
	savedToast: "Audit retention saved",
	startRun: (dryRun) => runAuditArchive({ dry_run: dryRun }),
	runQueuedToast: "Audit archive queued",
	startErrorMessage: (error) =>
		error instanceof Error
			? error.message
			: "Couldn't start the archive run.",
};

export function AuditRetentionSettings() {
	const retention = useRetentionPolicy(POLICY);
	const { status, draft, disabled, validationError } = retention;

	return (
		<Card>
			<CardHeader>
				<CardTitle>Audit Retention</CardTitle>
				<CardDescription>
					How long audit events stay in the database before they're
					archived, and how long the archive keeps them.
				</CardDescription>
			</CardHeader>
			<CardContent className="space-y-5">
				{retention.loadError && (
					<SettingsLoadError
						name="audit retention settings"
						onRetry={retention.retryLoad}
					/>
				)}
				{status && (
					<p className="text-sm text-muted-foreground [overflow-wrap:anywhere]">
						{storedSummary(status.info)}
					</p>
				)}

				<div className="grid gap-4 sm:grid-cols-2">
					<RetentionDaysField
						id="audit-retention-hot-days"
						label="Keep in database (days)"
						help="Older events move to the archive at the daily run."
						min={1}
						max={3650}
						value={draft.hotDays}
						invalid={validationError?.field === "hot"}
						disabled={disabled}
						onChange={(hotDays) => retention.editDraft({ hotDays })}
						onLeave={() => void retention.saveDraft(draft)}
					/>
					<RetentionDaysField
						id={ARCHIVE_INPUT_ID}
						label="Keep in archive (days)"
						help="Counted from when the event happened. Changes save when you leave the field."
						min={1}
						value={draft.archiveDays}
						invalid={validationError?.field === "archive"}
						disabled={disabled || draft.forever}
						onChange={(archiveDays) =>
							retention.editDraft({ archiveDays })
						}
						onLeave={() => void retention.saveDraft(draft)}
					/>
				</div>
				{validationError && (
					<p role="alert" className="text-sm text-destructive">
						{validationError.message}
					</p>
				)}

				<SettingsToggleRow
					id={FOREVER_SWITCH_ID}
					label="Keep archives forever"
					description="Archived events are never deleted."
					checked={draft.forever}
					disabled={disabled}
					busy={retention.busy}
					onChange={(forever) => retention.switchDraft({ forever })}
				/>

				{retention.failedSave && (
					<RetentionSaveError
						settingsName="audit retention settings"
						failed={retention.failedSave}
						onRetry={(edit) => void retention.saveDraft(edit)}
					/>
				)}

				<RetentionRunRow
					lastRun={status?.last_run && lastRunSummary(status.last_run)}
					run={retention.run}
					planSummary={(result) =>
						planSummary(result as unknown as AuditArchivePlan)
					}
					runIcon={Archive}
					disabled={disabled}
					onStart={(dryRun) => void retention.startRun(dryRun)}
				/>
			</CardContent>

			<ShortenRetentionDialog
				title="Shorten the archive window?"
				warning={retention.confirm?.warning ?? null}
				onCancel={retention.cancelShortening}
				onConfirm={retention.confirmShortening}
				onClosed={retention.restoreFocus}
			/>
		</Card>
	);
}
