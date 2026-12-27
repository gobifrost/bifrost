import type { ReactNode } from "react";
import { Eye, Loader2, type LucideIcon } from "lucide-react";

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
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { PlatformJob } from "@/services/platformJobs";
import type { FailedSave, RetentionRun } from "./useRetentionPolicy";

export function RetentionDaysField({
	id,
	label,
	help,
	min,
	max,
	value,
	invalid,
	disabled,
	onChange,
	onLeave,
}: {
	id: string;
	label: string;
	help?: string;
	min: number;
	max?: number;
	value: string;
	invalid?: boolean;
	disabled: boolean;
	onChange: (value: string) => void;
	onLeave: () => void;
}) {
	return (
		<div className="space-y-2">
			<Label htmlFor={id}>{label}</Label>
			<Input
				id={id}
				type="number"
				min={min}
				max={max}
				value={value}
				disabled={disabled}
				onChange={(event) => onChange(event.target.value)}
				onBlur={onLeave}
				aria-invalid={invalid}
				aria-describedby={help && `${id}-help`}
				className="min-h-11 w-full sm:w-32"
			/>
			{help && (
				<p
					id={`${id}-help`}
					className="text-xs text-muted-foreground"
				>
					{help}
				</p>
			)}
		</div>
	);
}

export function RetentionSaveError<Draft>({
	settingsName,
	failed,
	onRetry,
}: {
	settingsName: string;
	failed: FailedSave<Draft>;
	onRetry: (edit: Draft) => void;
}) {
	return (
		<div role="alert" className="space-y-3">
			<p className="text-sm text-destructive [overflow-wrap:anywhere]">
				{failed.action === "save"
					? `Couldn't save ${settingsName}`
					: "Couldn't check what this change deletes"}
				: {failed.message}
				{failed.retryable && " Your edit is ready to retry."}
			</p>
			{failed.retryable && (
				<Button
					type="button"
					variant="outline"
					className="min-h-11"
					onClick={() => onRetry(failed.edit)}
				>
					Retry save
				</Button>
			)}
		</div>
	);
}

/** The last run, a preview's outcome, and the buttons that start either. */
export function RetentionRunRow({
	lastRun,
	run,
	planSummary,
	runIcon: RunIcon,
	disabled,
	onStart,
}: {
	lastRun: ReactNode;
	run: RetentionRun;
	planSummary: (result: PlatformJob["result"]) => string;
	runIcon: LucideIcon;
	disabled: boolean;
	onStart: (dryRun: boolean) => void;
}) {
	const busy =
		run.kind === "starting" ||
		run.kind === "previewing" ||
		run.kind === "running";
	return (
		<div className="flex flex-col gap-3 border-t pt-5 sm:flex-row sm:items-center sm:justify-between">
			<div className="min-w-0 space-y-1 text-sm">
				{lastRun && <p className="text-muted-foreground">{lastRun}</p>}
				{run.kind === "previewing" && (
					<p role="status" className="text-muted-foreground">
						Preparing preview…
					</p>
				)}
				{run.kind === "planned" && (
					<p role="status">{planSummary(run.result)}</p>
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
					disabled={disabled || busy}
					onClick={() => onStart(true)}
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
					disabled={disabled || busy}
					onClick={() => onStart(false)}
				>
					{run.kind === "running" ? (
						<Loader2 className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none" />
					) : (
						<RunIcon className="mr-2 h-4 w-4" />
					)}
					Run now
				</Button>
			</div>
		</div>
	);
}

export function ShortenRetentionDialog({
	title,
	warning,
	onCancel,
	onConfirm,
	onClosed,
}: {
	title: string;
	/** What the edit deletes, or null while there is nothing to confirm. */
	warning: string | null;
	onCancel: () => void;
	onConfirm: () => void;
	onClosed: () => void;
}) {
	return (
		<AlertDialog
			open={warning !== null}
			onOpenChange={(open) => {
				if (!open) onCancel();
			}}
		>
			<AlertDialogContent
				onCloseAutoFocus={(event) => {
					event.preventDefault();
					onClosed();
				}}
			>
				<AlertDialogHeader>
					<AlertDialogTitle>{title}</AlertDialogTitle>
					<AlertDialogDescription>{warning}</AlertDialogDescription>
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
							onConfirm();
						}}
					>
						Delete and save
					</AlertDialogAction>
				</AlertDialogFooter>
			</AlertDialogContent>
		</AlertDialog>
	);
}
