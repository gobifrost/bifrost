import type { GitAppSetup } from "@/services/githubGitApp";
import { GitHubRegistrationLink } from "./GitHubRegistrationLink";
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
	setup,
	appName,
	target,
	open,
	pending,
	error,
	onOpenChange,
	onRemove,
}: {
	setup?: GitAppSetup;
	appName: string;
	target: "setup" | "source";
	open: boolean;
	pending: boolean;
	error: string | null;
	onOpenChange: (open: boolean) => void;
	onRemove: () => void;
}) {
	const isSetup = target === "setup";
	const registered = isSetup && setup?.registration_saved;
	const action = registered ? "Remove Connection" : "Remove Setup";

	return (
		<AlertDialog
			open={open}
			onOpenChange={(next) => !pending && onOpenChange(next)}
		>
			<AlertDialogTrigger asChild>
				<Button
					variant="ghost"
					disabled={pending}
					size={isSetup ? "icon-sm" : "default"}
					aria-label={isSetup ? action : undefined}
					title={isSetup ? action : undefined}
				>
					<Trash2 className="text-destructive" aria-hidden="true" />
					{!isSetup && "Remove from Bifrost"}
				</Button>
			</AlertDialogTrigger>
			<AlertDialogContent>
				<AlertDialogHeader>
					<AlertDialogTitle>
						{registered
							? "Remove GitHub Connection?"
							: isSetup
								? "Remove GitHub App Setup?"
								: "Remove Repository Source?"}
					</AlertDialogTitle>
					<AlertDialogDescription>
						Bifrost will delete the{" "}
						{registered
							? "connection"
							: isSetup
								? "unfinished setup"
								: "saved source"}{" "}
						for{" "}
						<strong className="font-medium text-foreground">
							{appName}
						</strong>{" "}
						and any credentials stored with it. The App will remain
						on GitHub.
					</AlertDialogDescription>
				</AlertDialogHeader>
				{setup && open && (
					<div className="space-y-2 rounded-md bg-muted p-3 text-sm">
						<h4 className="font-medium">
							Delete the App on GitHub
						</h4>
						<p>
							The owner can choose{" "}
							<strong>Advanced → Delete GitHub App</strong> to
							uninstall it from every account and stop all
							connections using it.
						</p>
						<GitHubRegistrationLink setup={setup} removal />
					</div>
				)}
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
						{pending
							? "Removing…"
							: registered
								? action
								: isSetup
									? "Remove Setup Only"
									: "Remove Permanently"}
					</Button>
				</AlertDialogFooter>
			</AlertDialogContent>
		</AlertDialog>
	);
}
