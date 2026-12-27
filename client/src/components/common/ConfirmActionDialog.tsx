import {
	useEffect,
	useRef,
	useState,
	type ReactNode,
	type RefObject,
} from "react";
import {
	AlertDialog,
	AlertDialogCancel,
	AlertDialogContent,
	AlertDialogDescription,
	AlertDialogFooter,
	AlertDialogHeader,
	AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { getErrorMessage } from "@/lib/api-error";
import { useDialogReturnFocus } from "@/hooks/useDialogReturnFocus";

/**
 * Confirms one async action. Stays open and locked while `onConfirm` runs, and
 * shows a rejection in place so the user can try again. The caller closes it.
 */
export function ConfirmActionDialog({
	title,
	description,
	errorTitle,
	action,
	pendingAction,
	retryAction = action,
	destructive = true,
	onConfirm,
	onOpenChange,
	returnFocusRef,
}: {
	title: string;
	description: ReactNode;
	errorTitle: string;
	action: string;
	pendingAction: string;
	/** Button label after a failed attempt. */
	retryAction?: string;
	destructive?: boolean;
	onConfirm: () => Promise<void>;
	onOpenChange: (open: boolean) => void;
	returnFocusRef?: RefObject<HTMLElement | null>;
}) {
	const busy = useRef(false);
	const [pending, setPending] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const errorRef = useRef<HTMLDivElement>(null);
	const returnFocus = useDialogReturnFocus(returnFocusRef, true);
	useEffect(() => {
		if (error) {
			errorRef.current?.focus();
			errorRef.current?.scrollIntoView({ block: "nearest" });
		}
	}, [error]);
	async function confirm() {
		if (busy.current) return;
		busy.current = true;
		setPending(true);
		setError(null);
		try {
			await onConfirm();
		} catch (cause) {
			setError(
				getErrorMessage(
					cause,
					"The request could not be completed. Try again.",
				),
			);
		} finally {
			busy.current = false;
			setPending(false);
		}
	}
	return (
		<AlertDialog
			open
			onOpenChange={(open) => {
				if (!busy.current) onOpenChange(open);
			}}
		>
			<AlertDialogContent
				{...returnFocus}
				className="max-h-[90dvh] overflow-y-auto"
				onEscapeKeyDown={(event) => {
					if (busy.current) event.preventDefault();
				}}
			>
				<AlertDialogHeader>
					<AlertDialogTitle>{title}</AlertDialogTitle>
					<AlertDialogDescription className="[overflow-wrap:anywhere]">
						{description}
					</AlertDialogDescription>
				</AlertDialogHeader>
				{error && (
					<div
						ref={errorRef}
						role="alert"
						tabIndex={-1}
						className="rounded-[var(--bf-radius-surface)] border border-destructive/30 bg-destructive/5 p-3 text-sm outline-none [overflow-wrap:anywhere]"
					>
						<p className="font-medium text-destructive">
							{errorTitle}
						</p>
						<p className="mt-1 text-muted-foreground">{error}</p>
					</div>
				)}
				<AlertDialogFooter>
					<AlertDialogCancel disabled={pending} className="min-h-11">
						Cancel
					</AlertDialogCancel>
					<Button
						variant={destructive ? "destructive" : "default"}
						disabled={pending}
						className="min-h-11"
						onClick={() => void confirm()}
					>
						{pending ? pendingAction : error ? retryAction : action}
					</Button>
				</AlertDialogFooter>
			</AlertDialogContent>
		</AlertDialog>
	);
}
