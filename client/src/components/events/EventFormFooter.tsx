import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DialogFooter } from "@/components/ui/dialog";

/** Cancel and submit buttons pinned below a scrolling event dialog form. */
export function EventFormFooter({
	submitLabel,
	pending,
	onCancel,
}: {
	submitLabel: string;
	pending: boolean;
	onCancel: () => void;
}) {
	return (
		<DialogFooter className="shrink-0 border-t pt-4">
			<Button
				type="button"
				variant="outline"
				className="min-h-11"
				disabled={pending}
				onClick={onCancel}
			>
				Cancel
			</Button>
			<Button type="submit" className="min-h-11" disabled={pending}>
				{pending && (
					<Loader2 className="mr-2 h-4 w-4 motion-safe:animate-spin" />
				)}
				{submitLabel}
			</Button>
		</DialogFooter>
	);
}
