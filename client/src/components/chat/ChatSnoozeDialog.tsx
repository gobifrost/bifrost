import { useState } from "react";
import { Clock } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DateTimePicker } from "@/components/ui/date-time-picker";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogFooter,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";

export interface ChatSnoozeDialogProps {
	open: boolean;
	onOpenChange: (open: boolean) => void;
	onSnooze: (until: string) => Promise<void>;
}

function tomorrowMorning(now: Date) {
	const next = new Date(now);
	next.setDate(next.getDate() + 1);
	next.setHours(9, 0, 0, 0);
	return next;
}

function nextMonday(now: Date) {
	const next = new Date(now);
	const days = ((8 - next.getDay()) % 7) || 7;
	next.setDate(next.getDate() + days);
	next.setHours(9, 0, 0, 0);
	return next;
}

export function ChatSnoozeDialog(props: ChatSnoozeDialogProps) {
	return props.open ? <OpenChatSnoozeDialog {...props} /> : null;
}

function OpenChatSnoozeDialog({
	open,
	onOpenChange,
	onSnooze,
}: ChatSnoozeDialogProps) {
	const [date, setDate] = useState<Date | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [pending, setPending] = useState(false);


	async function snooze(until: Date) {
		if (until.getTime() <= Date.now()) {
			setError("Choose a future date and time.");
			return;
		}
		setError(null);
		setPending(true);
		try {
			await onSnooze(until.toISOString());
			onOpenChange(false);
		} catch {
			setError("Could not snooze this chat. Try again.");
		} finally {
			setPending(false);
		}
	}

	const [now] = useState(() => new Date());
	const presets = [
		{ name: "In 1 Hour", until: new Date(now.getTime() + 60 * 60 * 1000) },
		{ name: "Tomorrow Morning", until: tomorrowMorning(now) },
		{ name: "Next Monday", until: nextMonday(now) },
	];

	return (
		<Dialog
			open={open}
			onOpenChange={(next) => {
				if (!pending) onOpenChange(next);
			}}
		>
			<DialogContent className="max-w-sm">
				<DialogHeader>
					<DialogTitle>Snooze Chat</DialogTitle>
					<DialogDescription>
						Choose when this chat should return to your list. Times use your local time zone.
					</DialogDescription>
				</DialogHeader>
				<div className="grid gap-2 sm:grid-cols-3">
					{presets.map((preset) => (
						<Button
							key={preset.name}
							type="button"
							variant="outline"
							className="min-h-11 whitespace-normal"
							disabled={pending}
							onClick={() => void snooze(preset.until)}
						>
							<Clock className="size-4" aria-hidden="true" />
							{preset.name}
						</Button>
					))}
				</div>
				<form
					className="space-y-3 border-t pt-4"
					onSubmit={(event) => {
						event.preventDefault();
						if (!date) {
							setError("Choose a future date and time.");
							return;
						}
						void snooze(date);
					}}
				>
					<DateTimePicker
						value={date}
						onChange={(next) => {
							setDate(next);
							setError(null);
						}}
						minDate={now}
						ariaLabel="Choose Snooze Date and Time"
						placeholder="Choose date and time"
						aria-invalid={Boolean(error)}
						aria-describedby={error ? "chat-snooze-error" : undefined}
						className="max-w-none"
					/>
					{error && (
						<p id="chat-snooze-error" role="alert" className="text-sm text-destructive">
							{error}
						</p>
					)}
					<DialogFooter>
						<Button type="button" variant="outline" disabled={pending} onClick={() => onOpenChange(false)}>
							Cancel
						</Button>
						<Button type="submit" disabled={pending}>
							{pending ? "Snoozing…" : "Snooze Until"}
						</Button>
					</DialogFooter>
				</form>
			</DialogContent>
		</Dialog>
	);
}
