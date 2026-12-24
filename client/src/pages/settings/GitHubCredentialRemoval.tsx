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
					aria-label={isSetup ? "Remove Setup" : undefined}
					title={isSetup ? "Remove Setup" : undefined}
				>
					<Trash2 className="text-destructive" aria-hidden="true" />
					{!isSetup && "Remove from Bifrost"}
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
				{setup && open && (
					<div className="space-y-2 rounded-md bg-muted p-3 text-sm">
						<h4 className="font-medium">
							Delete the App on GitHub
						</h4>
						<p>
							Only the owner can delete the registration. In
							GitHub, choose{" "}
							<strong>Advanced → Delete GitHub App</strong>. This
							uninstalls the App from every account and stops all
							connections using it.
						</p>
						<GitHubRegistrationLink setup={setup} removal />
						<p className="text-muted-foreground">
							To start over, remove this setup in Bifrost, then
							choose Add Connection.
						</p>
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
							: isSetup
								? "Remove Setup Only"
								: "Remove Permanently"}
					</Button>
				</AlertDialogFooter>
			</AlertDialogContent>
		</AlertDialog>
	);
}
