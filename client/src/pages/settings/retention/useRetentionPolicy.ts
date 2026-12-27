import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { ApiError, getErrorMessage } from "@/lib/api-error";
import {
	watchAuditJob,
	type PlatformJobAccepted,
} from "@/services/auditRetention";
import type { PlatformJob } from "@/services/platformJobs";

/** Statuses after which a platform job reports nothing more. */
export const TERMINAL = new Set([
	"succeeded",
	"failed",
	"cancelled",
	"requires_action",
]);

export type FieldError = { field?: string; message: string };

export type FailedSave<Draft> = {
	edit: Draft;
	action: "save" | "preview";
	message: string;
	/** Network and server errors can be retried; a refused request cannot. */
	retryable: boolean;
};

export type RetentionRun =
	| { kind: "idle" | "starting" | "previewing" | "running" }
	| { kind: "planned"; result: PlatformJob["result"] }
	| { kind: "failed"; message: string };

/** What differs between the retention cards. Limits and copy live here. */
export interface RetentionPolicy<Draft, Settings, Status> {
	/** Shown (disabled) until the saved policy loads: the server defaults. */
	defaults: Draft;
	load: () => Promise<Status>;
	save: (settings: Settings) => Promise<Status>;
	/** The form for saved settings. `current` keeps values they don't carry. */
	toDraft: (settings: Settings, current: Draft) => Draft;
	/** The settings a draft would save, or why it cannot be saved. */
	validate: (draft: Draft) => { settings: Settings } | { error: FieldError };
	unchanged: (saved: Settings, next: Settings) => boolean;
	/** Whether an edit deletes data sooner, so it needs a confirmation. */
	shortens: (saved: Settings, next: Settings) => boolean;
	/** What the confirmation says an edit deletes. */
	previewWarning: (next: Settings) => Promise<string>;
	/** The id of the control a confirmation gives focus back to. */
	confirmedFrom: (saved: Settings) => string;
	savedToast: string;
	startRun: (dryRun: boolean) => Promise<PlatformJobAccepted>;
	runQueuedToast: string;
	startErrorMessage: (error: unknown) => string;
}

export function parseDays(value: string): number | null {
	const days = Number(value);
	return value.trim() && Number.isInteger(days) ? days : null;
}

function failure<Draft>(
	edit: Draft,
	action: FailedSave<Draft>["action"],
	error: unknown,
): FailedSave<Draft> {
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

/**
 * Load, edit, save and run one retention policy. An edit that deletes data
 * sooner waits in `confirm` until the user accepts what it deletes. `policy`
 * must be a stable reference: a new one reloads the settings.
 */
export function useRetentionPolicy<
	Draft,
	Settings,
	Status extends { settings: Settings },
>(policy: RetentionPolicy<Draft, Settings, Status>, onSaved?: () => void) {
	const [status, setStatus] = useState<Status | null>(null);
	const [draft, setDraft] = useState(policy.defaults);
	const [loading, setLoading] = useState(true);
	const [loadError, setLoadError] = useState(false);
	const [loadAttempt, setLoadAttempt] = useState(0);
	const [saving, setSaving] = useState(false);
	const [validationError, setValidationError] = useState<FieldError | null>(
		null,
	);
	const [failedSave, setFailedSave] = useState<FailedSave<Draft> | null>(
		null,
	);
	const [confirm, setConfirm] = useState<{
		settings: Settings;
		warning: string;
	} | null>(null);
	const [run, setRun] = useState<RetentionRun>({ kind: "idle" });
	const savePending = useRef(false);
	const stopWatching = useRef<(() => void) | null>(null);
	// The control to focus after the shorten dialog closes and saving ends.
	const returnFocusTo = useRef<string | null>(null);

	const showSaved = useCallback(
		(next: Status) => {
			setStatus(next);
			setDraft((current) => policy.toDraft(next.settings, current));
		},
		[policy],
	);

	useEffect(() => {
		let active = true;
		policy
			.load()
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
	}, [policy, showSaved, loadAttempt]);

	useEffect(() => () => stopWatching.current?.(), []);

	const commit = async (settings: Settings, edit: Draft) => {
		savePending.current = true;
		setSaving(true);
		try {
			showSaved(await policy.save(settings));
			onSaved?.();
			toast.success(policy.savedToast);
		} catch (error) {
			setFailedSave(failure(edit, "save", error));
		} finally {
			savePending.current = false;
			setSaving(false);
		}
	};

	const saveDraft = async (edit: Draft) => {
		if (loading || loadError || !status || savePending.current) return;
		const checked = policy.validate(edit);
		if ("error" in checked) {
			setValidationError(checked.error);
			return;
		}
		setValidationError(null);
		setFailedSave(null);
		const saved = status.settings;
		const next = checked.settings;
		if (policy.unchanged(saved, next)) return;
		if (!policy.shortens(saved, next)) {
			await commit(next, edit);
			return;
		}
		savePending.current = true;
		setSaving(true);
		try {
			const warning = await policy.previewWarning(next);
			returnFocusTo.current = policy.confirmedFrom(saved);
			setConfirm({ settings: next, warning });
		} catch (error) {
			setFailedSave(failure(edit, "preview", error));
		} finally {
			savePending.current = false;
			setSaving(false);
		}
	};

	const startRun = async (dryRun: boolean) => {
		setRun({ kind: "starting" });
		let jobId: string;
		try {
			jobId = (await policy.startRun(dryRun)).job_id;
		} catch (error) {
			setRun({
				kind: "failed",
				message: policy.startErrorMessage(error),
			});
			return;
		}
		if (!dryRun) {
			toast.success(policy.runQueuedToast, {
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
				setRun({ kind: "planned", result: job.result });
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
			void policy.load().then(setStatus, () => undefined);
		});
	};

	/** Focus the control a confirmation came from, once it is enabled again. */
	const restoreFocus = useCallback(() => {
		if (!returnFocusTo.current) return;
		const target = document.getElementById(returnFocusTo.current);
		if (!target || target.hasAttribute("disabled")) return;
		target.focus();
		returnFocusTo.current = null;
	}, []);

	const disabled = loading || saving || loadError || confirm !== null;

	useEffect(() => {
		if (!disabled) restoreFocus();
	}, [disabled, restoreFocus]);

	return {
		status,
		draft,
		disabled,
		busy: loading
			? ("loading" as const)
			: saving
				? ("saving" as const)
				: undefined,
		loadError,
		retryLoad: () => {
			setLoading(true);
			setLoadError(false);
			setLoadAttempt((value) => value + 1);
		},
		validationError,
		failedSave,
		/** Change a field that saves when the user leaves it. */
		editDraft: (change: Partial<Draft>) => {
			setDraft((current) => ({ ...current, ...change }));
			setValidationError(null);
		},
		/** Change a switch, which saves at once. */
		switchDraft: (change: Partial<Draft>) => {
			const edit = { ...draft, ...change };
			setDraft(edit);
			void saveDraft(edit);
		},
		saveDraft,
		confirm,
		confirmShortening: () => {
			if (!confirm) return;
			setConfirm(null);
			void commit(confirm.settings, draft);
		},
		cancelShortening: () => {
			setConfirm(null);
			if (status) showSaved(status);
		},
		restoreFocus,
		run,
		startRun,
	};
}
