import { Loader2, Trash2 } from "lucide-react";
import {
	AlertDialog,
	AlertDialogCancel,
	AlertDialogContent,
	AlertDialogDescription,
	AlertDialogFooter,
	AlertDialogHeader,
	AlertDialogTitle,
	AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";

export function GitHubCredentialRemoval({
	appName,
	target,
	open,
	pending,
	error,
	onOpenChange,
	onRemove,
}: {
	appName: string;
	target: "setup" | "source";
	open: boolean;
	pending: boolean;
	error: string | null;
	onOpenChange: (open: boolean) => void;
	onRemove: () => void;
}) {
	const isSetup = target === "setup";

	return (
		<AlertDialog
			open={open}
			onOpenChange={(next) => !pending && onOpenChange(next)}
		>
			<AlertDialogTrigger asChild>
				<Button variant="ghost" disabled={pending}>
					<Trash2 className="text-destructive" aria-hidden="true" />
					{isSetup ? "Remove Setup" : "Remove from Bifrost"}
				</Button>
			</AlertDialogTrigger>
			<AlertDialogContent>
				<AlertDialogHeader>
					<AlertDialogTitle>
						{isSetup
							? "Remove GitHub App Setup?"
							: "Remove Repository Source?"}
					</AlertDialogTitle>
					<AlertDialogDescription>
						Bifrost will delete the{" "}
						{isSetup ? "unfinished setup" : "saved source"} for{" "}
						<strong className="font-medium text-foreground">
							{appName}
						</strong>{" "}
						and any credentials stored with it. The App will remain
						on GitHub.
					</AlertDialogDescription>
				</AlertDialogHeader>
				{error && (
					<p role="alert" className="text-sm text-destructive">
						{error}
					</p>
				)}
				<AlertDialogFooter>
					<AlertDialogCancel disabled={pending}>
						Cancel
					</AlertDialogCancel>
					<Button
						variant="destructive"
						disabled={pending}
						onClick={onRemove}
					>
						{pending && (
							<Loader2
								className="motion-safe:animate-spin"
								aria-hidden="true"
							/>
						)}
						{pending ? "Removing…" : "Remove Permanently"}
					</Button>
				</AlertDialogFooter>
			</AlertDialogContent>
		</AlertDialog>
	);
}
