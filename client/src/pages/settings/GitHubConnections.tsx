import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
	DropdownMenu,
	DropdownMenuTrigger,
	DropdownMenuContent,
	DropdownMenuItem,
} from "@/components/ui/dropdown-menu";
import { Ellipsis, Plus } from "lucide-react";
import { useAuth } from "@/contexts/AuthContext";
import { OrganizationSelect } from "@/components/forms/OrganizationSelect";
import { Button } from "@/components/ui/button";
import {
	Card,
	CardHeader,
	CardContent,
	CardDescription,
} from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { GitHubHelp } from "./GitHubHelp";
import { GitHubCredentialRemoval } from "./GitHubCredentialRemoval";
import { GitHubAppSetup } from "./GitHubAppSetup";
import {
	disconnectSolutionGitSource,
	listGitHubConnections,
	renameGitHubConnection,
	removeSolutionGitSource,
	reuseSolutionGitApp,
	type GitAppSetup,
} from "@/services/githubGitApp";

export function useGitHubConnections(scope: string | null) {
	return useQuery({
		queryKey: ["github-connections", scope],
		queryFn: () => listGitHubConnections(scope),
	});
}

export function GitHubConnections({
	callbackSetup,
	requestedScope,
	open,
	setOpen,
	tokenRepo,
	onClose,
}: {
	callbackSetup?: GitAppSetup;
	requestedScope?: string | null;
	open: boolean;
	setOpen: (open: boolean) => void;
	tokenRepo?: string | null;
	onClose: () => void;
}) {
	const { user } = useAuth();
	const home = user?.organizationId ?? null;
	const [scope, setScope] = useState(
		callbackSetup
			? (callbackSetup.source_organization_id ?? null)
			: requestedScope === "global"
				? null
				: requestedScope || home,
	);
	const sources = useGitHubConnections(scope);
	const cache = useQueryClient();

	const [draft, setDraft] = useState<GitAppSetup | undefined | null>(
		callbackSetup,
	);
	const [editing, setEditing] = useState<string | null>(null);
	const [name, setName] = useState("");
	const [removing, setRemoving] = useState<string | null>(null);
	const [pending, setPending] = useState(false);
	const [error, setError] = useState<string | null>(null);
	function close() {
		setDraft(null);
		setOpen(false);
		setError(null);
		onClose();
	}
	async function refresh() {
		await cache.invalidateQueries({
			queryKey: ["github-connections", scope],
		});
		await cache.invalidateQueries({ queryKey: ["solution-git-sources"] });
	}
	async function perform(action: () => Promise<void>) {
		setPending(true);
		setError(null);
		try {
			await action();
		} catch (e) {
			setError(
				e instanceof Error
					? e.message
					: "Could not update GitHub access.",
			);
		} finally {
			setPending(false);
		}
	}
	return (
		<Card>
			<CardHeader>
				<div className="flex flex-wrap items-center justify-between gap-2">
					<h3 className="text-base font-semibold">Connections</h3>
					<Button
						variant="outline"
						size="sm"
						disabled={pending}
						onClick={() => {
							if (open) close();
							else {
								setDraft(undefined);
								setOpen(true);
							}
						}}
					>
						{open ? (
							"Close Setup"
						) : (
							<>
								<Plus />
								Add Connection
							</>
						)}
					</Button>
				</div>
				<CardDescription>
					Use a GitHub App for Workspace Sync or private Solutions.
					Public Solutions need no connection.
				</CardDescription>
			</CardHeader>
			<CardContent className="space-y-4">
				<details>
					<summary className="cursor-pointer text-sm font-medium">
						Organization Access
					</summary>
					<div className="mt-2 max-w-sm space-y-2">
						<div className="flex items-center gap-1">
							<Label htmlFor="connection-org">
								Manage Connections For
							</Label>
							<GitHubHelp label="About Organization Access">
								Only Solutions installed in this organization
								can use these connections. Global applies only
								to global installs. Workspace Sync uses your
								current organization.
							</GitHubHelp>
						</div>
						<OrganizationSelect
							id="connection-org"
							showGlobal
							value={scope}
							disabled={pending || !!draft}
							onChange={(value) => {
								setScope(value ?? null);
								setDraft(null);
								setEditing(null);
								setRemoving(null);
								setError(null);
							}}
						/>
					</div>
				</details>
				{scope !== home && (
					<p className="text-sm text-muted-foreground">
						Viewing connections outside your workspace. Expand
						Organization Access to change the selection.
					</p>
				)}
				{error && !removing && (
					<p role="alert" className="text-sm text-destructive">
						{error}
					</p>
				)}
				{sources.error && (
					<p role="alert" className="text-sm text-destructive">
						{sources.error.message}
					</p>
				)}
				{sources.isLoading && <p role="status">Loading connections…</p>}
				{scope === home && tokenRepo && (
					<div className="flex flex-wrap items-center gap-2 text-sm">
						<strong>Personal Access Token</strong>
						<Badge variant="secondary">Workspace Only</Badge>
						<span className="break-all">{tokenRepo}</span>
					</div>
				)}
				<div className="divide-y empty:hidden">
					{sources.data?.connections.map((c) => (
						<div
							key={c.id}
							className="flex flex-wrap items-center justify-between gap-3 py-3"
						>
							<div className="min-w-0 space-y-1">
								<div className="flex flex-wrap items-center gap-2">
									<strong className="break-all text-sm">
										{c.name ?? c.app_name}
									</strong>
									<Badge
										variant={
											c.enabled ? "secondary" : "outline"
										}
									>
										{!c.enabled
											? "Disconnected"
											: c.workspace_bound
												? "Workspace Sync"
												: c.can_write
													? "Read and Write"
													: "Read Only"}
									</Badge>
								</div>
								<p className="break-all text-sm text-muted-foreground">
									{c.repositories
										.map((r) => r.full_name)
										.join(", ")}
								</p>
							</div>
							{editing === c.id ? (
								<form
									className="flex flex-wrap gap-2"
									onSubmit={(event) => {
										event.preventDefault();
										void perform(async () => {
											await renameGitHubConnection(
												c.id,
												scope,
												name.trim(),
											);
											setEditing(null);
											await refresh();
										});
									}}
								>
									<Input
										aria-label="Connection Name"
										value={name}
										maxLength={100}
										onChange={(e) =>
											setName(e.target.value)
										}
									/>
									<Button
										size="sm"
										disabled={!name.trim() || pending}
									>
										Save Name
									</Button>
									<Button
										type="button"
										size="sm"
										variant="ghost"
										onClick={() => setEditing(null)}
									>
										Cancel
									</Button>
								</form>
							) : (
								<div className="flex flex-wrap gap-1">
									<Button
										size="sm"
										variant="outline"
										disabled={pending}
										onClick={() =>
											void perform(async () => {
												const setup =
													await reuseSolutionGitApp(
														scope,
														c.workspace_bound
															? undefined
															: c.id,
													);
												setDraft(setup);
												setOpen(true);
											})
										}
									>
										{c.enabled
											? "Manage Repositories"
											: "Reconnect"}
									</Button>
									{!c.workspace_bound && (
										<>
											<DropdownMenu>
												<DropdownMenuTrigger asChild>
													<Button
														size="icon-sm"
														variant="ghost"
														disabled={pending}
														aria-label={`Actions for ${c.name ?? c.app_name}`}
													>
														<Ellipsis />
													</Button>
												</DropdownMenuTrigger>
												<DropdownMenuContent align="end">
													<DropdownMenuItem
														onSelect={() => {
															setEditing(c.id);
															setName(
																c.name ??
																	c.app_name,
															);
														}}
													>
														Rename
													</DropdownMenuItem>
													{c.enabled && (
														<DropdownMenuItem
															variant="destructive"
															onSelect={() =>
																void perform(
																	async () => {
																		await disconnectSolutionGitSource(
																			c.id,
																			scope,
																		);
																		await refresh();
																	},
																)
															}
														>
															Disconnect
														</DropdownMenuItem>
													)}
												</DropdownMenuContent>
											</DropdownMenu>
											{!c.enabled && (
												<GitHubCredentialRemoval
													target="source"
													appName={
														c.name ?? c.app_name
													}
													pending={pending}
													error={error}
													open={removing === c.id}
													onOpenChange={(v) => {
														setRemoving(
															v ? c.id : null,
														);
														setError(null);
													}}
													onRemove={() =>
														void perform(
															async () => {
																await removeSolutionGitSource(
																	c.id,
																	scope,
																);
																setRemoving(
																	null,
																);
																await refresh();
															},
														)
													}
												/>
											)}
										</>
									)}
								</div>
							)}
						</div>
					))}
				</div>
				{open && (
					<div className="space-y-3 border-t pt-4">
						<h4 className="font-medium">GitHub App Connection</h4>
						<GitHubAppSetup
							key={String(scope) + draft?.setup_id}
							purpose="solution"
							sourceOrganizationId={scope}
							initialSetup={draft}
							resumeSourceScope={scope}
							connectedWithApp={false}
							onReady={() => undefined}
							onMigrated={() => {
								close();
								void refresh();
							}}
						/>
					</div>
				)}
			</CardContent>
		</Card>
	);
}
