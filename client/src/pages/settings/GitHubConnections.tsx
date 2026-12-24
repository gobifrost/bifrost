import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
	DropdownMenu,
	DropdownMenuTrigger,
	DropdownMenuContent,
	DropdownMenuItem,
} from "@/components/ui/dropdown-menu";
import { Building2, Ellipsis, Globe, Plug, Plus, Webhook } from "lucide-react";
import { useOrganizations } from "@/hooks/useOrganizations";
import { useOrganizationName } from "@/hooks/useOrganizationName";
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
import { GitHubTokenSwitch } from "./GitHubTokenSwitch";
import { GitHubHelp } from "./GitHubHelp";
import { GitHubCredentialRemoval } from "./GitHubCredentialRemoval";
import { GitHubAppSetup } from "./GitHubAppSetup";
import {
	configureGitAppWebhook,
	disconnectSolutionGitSource,
	listGitHubConnections,
	renameGitHubConnection,
	removeSolutionGitSource,
	reuseSolutionGitApp,
	saveSolutionToken,
	type GitAppSetup,
	type SolutionGitSource,
} from "@/services/githubGitApp";

export function useGitHubConnections(scope?: string | null) {
	return useQuery({
		queryKey: ["github-connections"],
		queryFn: () => listGitHubConnections(),
		select: (data) =>
			scope === undefined
				? data
				: {
						connections: data.connections.filter(
							(c) => c.organization_id === scope,
						),
					},
	});
}

export function GitHubConnections({
	children,
	callbackSetup,
	requestedScope,
	open,
	setOpen,
	tokenRepo,
	initialAuth,
	onClose,
}: {
	children?: React.ReactNode;
	callbackSetup?: GitAppSetup;
	requestedScope?: string | null;
	open: boolean;
	setOpen: (open: boolean) => void;
	tokenRepo?: string | null;
	initialAuth?: "app" | "token";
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
	const sources = useGitHubConnections();
	const { data: organizations } = useOrganizations();
	const orgName = useOrganizationName(organizations);
	const cache = useQueryClient();

	const [draft, setDraft] = useState<GitAppSetup | undefined | null>(
		callbackSetup,
	);
	const [usingToken, setUsingToken] = useState(
		!callbackSetup && initialAuth === "token",
	);
	const [tokenName, setTokenName] = useState("");
	const [tokenRepository, setTokenRepository] = useState("");
	const [solutionToken, setSolutionToken] = useState("");
	const [editing, setEditing] = useState<string | null>(null);
	const [name, setName] = useState("");
	const [removing, setRemoving] = useState<string | null>(null);
	const [webhookSource, setWebhookSource] =
		useState<SolutionGitSource | null>(null);
	const [webhookSecret, setWebhookSecret] = useState("");
	const [webhookUrl, setWebhookUrl] = useState<string | null>(null);
	const [pending, setPending] = useState(false);
	const [error, setError] = useState<string | null>(null);
	function close() {
		setDraft(null);
		setScope(home);
		setSolutionToken("");
		setTokenName("");
		setTokenRepository("");
		setOpen(false);
		setError(null);
		setWebhookSource(null);
		setWebhookSecret("");
		setWebhookUrl(null);
		onClose();
	}
	async function refresh() {
		await cache.invalidateQueries({
			queryKey: ["github-connections"],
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
				<div className="flex min-w-0 flex-col gap-3 @sm/card-header:flex-row @sm/card-header:items-center @sm/card-header:justify-between">
					<div className="flex items-center gap-2">
						<Plug
							className="size-5 text-primary"
							aria-hidden="true"
						/>
						<h3 className="text-base font-semibold">Connections</h3>
						<GitHubHelp label="About Connection Access">
							A connection can only be used by Solutions in its
							organization. Global connections are for global
							installs only. Workspace Sync uses your current
							organization.
						</GitHubHelp>
					</div>
					<Button
						aria-expanded={open}
						className="w-full @sm/card-header:w-auto"
						variant={open ? "outline" : "default"}
						size="sm"
						disabled={pending}
						onClick={() => {
							if (open) close();
							else {
								setDraft(undefined);
								setWebhookSource(null);
								setWebhookSecret("");
								setWebhookUrl(null);
								setUsingToken(false);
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
					Save a GitHub App, then grant repositories to Solutions or
					Workspace Sync. Public Solutions need no connection.
				</CardDescription>
			</CardHeader>
			<CardContent className="space-y-4">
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
				{tokenRepo && (
					<div className="flex flex-wrap items-center gap-2 text-sm">
						<strong>Personal Access Token</strong>
						<Badge variant="outline">{orgName(home)}</Badge>
						<Badge variant="secondary">Workspace Only</Badge>
						<span className="break-all">{tokenRepo}</span>
					</div>
				)}
				<div className="divide-y empty:hidden">
					{sources.data?.connections.map((c) => (
						<div
							key={c.id}
							className="flex flex-wrap items-start justify-between gap-3 py-3"
						>
							<div className="min-w-0 space-y-2">
								<div className="flex flex-wrap items-center gap-2">
									<strong className="break-all text-sm">
										{c.name ?? c.app_name}
									</strong>
									<Badge
										variant={
											!c.enabled
												? "outline"
												: c.workspace_bound
													? "success"
													: c.can_write
														? "power"
														: "info"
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
								<div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted-foreground">
									<span
										className="inline-flex items-center gap-1"
										data-pii
									>
										{c.organization_id ? (
											<Building2
												className="size-3.5"
												aria-hidden="true"
											/>
										) : (
											<Globe
												className="size-3.5"
												aria-hidden="true"
											/>
										)}
										{orgName(c.organization_id)}
									</span>
									{c.auth_kind !== "pat" && (
										<span className="break-all">
											{c.installation_account ??
												c.app_name}{" "}
											· Installation #{c.installation_id}
										</span>
									)}
								</div>
								<div className="space-y-1 text-sm text-muted-foreground">
									{c.repositories.length ? (
										<div className="space-y-1">
											<p className="text-xs font-medium">
												Approved Repositories
											</p>
											<ul className="max-h-40 space-y-1 overflow-auto">
												{c.repositories.map((repo) => (
													<li
														key={repo.id}
														className="[overflow-wrap:anywhere]"
													>
														{repo.full_name}
													</li>
												))}
											</ul>
										</div>
									) : (
										<p>No repositories approved</p>
									)}
									{c.workspace_repository && (
										<p className="break-all">
											Workspace Sync ·{" "}
											{c.workspace_repository}
										</p>
									)}
									{c.solution_bindings?.map((binding) => (
										<p
											key={binding.id}
											className="[overflow-wrap:anywhere]"
										>
											<a
												className="text-primary underline underline-offset-4"
												href={
													"/solutions/" + binding.id
												}
											>
												{binding.name}
											</a>{" "}
											· {binding.repository}
										</p>
									))}
									{!c.workspace_bound &&
										!c.solution_bindings?.length &&
										c.enabled && <p>No active bindings</p>}
								</div>
							</div>
							{editing === c.id ? (
								<form
									className="flex flex-wrap gap-2"
									onSubmit={(event) => {
										event.preventDefault();
										void perform(async () => {
											await renameGitHubConnection(
												c.id,
												c.organization_id,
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
									{c.auth_kind !== "pat" && (
										<Button
											size="sm"
											variant="outline"
											disabled={pending}
											onClick={() =>
												void perform(async () => {
													const setup =
														await reuseSolutionGitApp(
															c.organization_id,
															c.workspace_bound
																? undefined
																: c.id,
														);
													setWebhookSource(null);
													setWebhookSecret("");
													setWebhookUrl(null);
													setScope(c.organization_id);
													setUsingToken(false);
													setDraft(setup);
													setOpen(true);
												})
											}
										>
											{c.enabled
												? "Manage Repositories"
												: "Reconnect"}
										</Button>
									)}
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
													{c.auth_kind !== "pat" &&
														c.enabled && (
															<DropdownMenuItem
																onSelect={() => {
																	setWebhookSource(
																		c,
																	);
																	setWebhookSecret(
																		"",
																	);
																	setWebhookUrl(
																		null,
																	);
																	setOpen(
																		false,
																	);
																}}
															>
																<Webhook />
																{c.webhook_enabled
																	? "Update Webhook"
																	: "Set Up Webhook"}
															</DropdownMenuItem>
														)}
													{c.enabled && (
														<DropdownMenuItem
															variant="destructive"
															onSelect={() =>
																void perform(
																	async () => {
																		await disconnectSolutionGitSource(
																			c.id,
																			c.organization_id,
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
																	c.organization_id,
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
				{children}
				{!open && (
					<GitHubAppSetup
						purpose="solution"
						hideRegistration
						homeScope={home}
						connectedWithApp={false}
						onConnectionSaved={refresh}
						onReady={() => undefined}
						onMigrated={refresh}
					/>
				)}
				{webhookSource && (
					<form
						className="space-y-3 rounded-md border bg-muted/20 p-4"
						onSubmit={(event) => {
							event.preventDefault();
							void perform(async () => {
								const configured = await configureGitAppWebhook(
									webhookSource.id,
									webhookSource.organization_id,
									webhookSecret,
								);
								setWebhookSource(configured.source);
								setWebhookSecret("");
								setWebhookUrl(configured.webhook_url);
								await refresh();
							});
						}}
					>
						<h4 className="font-medium">
							GitHub App Webhook ·{" "}
							{webhookSource.name ?? webhookSource.app_name} (
							{orgName(webhookSource.organization_id)})
						</h4>
						<p className="text-sm text-muted-foreground">
							Use the same secret of at least 20 characters here
							and in your GitHub App settings.
						</p>
						<div className="max-w-lg space-y-2">
							<Label htmlFor="github-webhook-secret">
								Webhook Secret
							</Label>
							<Input
								id="github-webhook-secret"
								type="password"
								value={webhookSecret}
								autoComplete="new-password"
								disabled={pending}
								onChange={(event) =>
									setWebhookSecret(event.target.value)
								}
							/>
						</div>
						<div className="flex flex-wrap gap-2">
							<Button
								disabled={pending || webhookSecret.length < 20}
							>
								Save Webhook Secret
							</Button>
							<Button
								type="button"
								variant="ghost"
								disabled={pending}
								onClick={() => {
									setWebhookSource(null);
									setWebhookSecret("");
									setWebhookUrl(null);
								}}
							>
								Cancel
							</Button>
						</div>
						{webhookUrl && (
							<div className="space-y-2">
								<Label htmlFor="github-webhook-url">
									Webhook URL
								</Label>
								<Input
									id="github-webhook-url"
									value={webhookUrl}
									readOnly
								/>
								<p className="text-sm text-muted-foreground">
									In GitHub App settings, enable webhooks, use
									this URL, and select Push and Release
									events.
								</p>
							</div>
						)}
					</form>
				)}
				{open && (
					<div className="space-y-3 border-t pt-4">
						<h4 className="font-medium">
							{draft?.source_id
								? "Manage Repositories"
								: "Add Connection"}
						</h4>
						<div className="space-y-2">
							<Label htmlFor="connection-org">
								Bifrost Organization
							</Label>
							<OrganizationSelect
								id="connection-org"
								showGlobal
								value={scope}
								disabled={pending || !!draft}
								onChange={(value) => {
									setScope(value ?? null);
									setSolutionToken("");
									setError(null);
								}}
							/>
							<p className="text-xs text-muted-foreground">
								{scope === null
									? "Global connections are available only to global Solution installs."
									: "Only Solutions in this Bifrost organization can use the connection. Choose the GitHub account separately."}
							</p>
						</div>
						{!draft && (
							<GitHubTokenSwitch
								checked={usingToken}
								disabled={pending}
								onCheckedChange={(checked) => {
									setUsingToken(checked);
									setSolutionToken("");
									setError(null);
								}}
							>
								A GitHub App supports multiple repositories and
								Workspace Sync. A personal token gives Solutions
								read access to one repository.
							</GitHubTokenSwitch>
						)}
						{!usingToken ? (
							<GitHubAppSetup
								key={String(scope) + draft?.setup_id}
								purpose="solution"
								sourceOrganizationId={scope}
								homeScope={home}
								onConnectionSaved={() => {
									close();
									void refresh();
								}}
								initialSetup={draft}
								resumeSourceScope={scope}
								connectedWithApp={false}
								onReady={() => undefined}
								onMigrated={() => {
									close();
									void refresh();
								}}
							/>
						) : (
							<form
								className="max-w-lg space-y-3"
								onSubmit={(event) => {
									event.preventDefault();
									void perform(async () => {
										await saveSolutionToken(
											scope,
											tokenName,
											tokenRepository,
											solutionToken,
										);
										setTokenName("");
										setTokenRepository("");
										setSolutionToken("");
										close();
										await refresh();
									});
								}}
							>
								<p className="text-sm text-muted-foreground">
									Use a fine-grained personal access token
									limited to this private Solution repository.
								</p>
								<div className="space-y-2">
									<Label htmlFor="solution-token-name">
										Connection Name
									</Label>
									<Input
										id="solution-token-name"
										value={tokenName}
										onChange={(event) =>
											setTokenName(event.target.value)
										}
									/>
								</div>
								<div className="space-y-2">
									<Label htmlFor="solution-token-repository">
										Repository
									</Label>
									<Input
										id="solution-token-repository"
										value={tokenRepository}
										placeholder="owner/repository"
										onChange={(event) =>
											setTokenRepository(
												event.target.value,
											)
										}
									/>
								</div>
								<div className="space-y-2">
									<Label htmlFor="solution-token-secret">
										Personal Access Token
									</Label>
									<Input
										id="solution-token-secret"
										type="password"
										value={solutionToken}
										autoComplete="new-password"
										onChange={(event) =>
											setSolutionToken(event.target.value)
										}
									/>
								</div>
								<Button
									disabled={
										pending ||
										!tokenName.trim() ||
										!tokenRepository.trim() ||
										!solutionToken
									}
								>
									Save Connection
								</Button>
							</form>
						)}
					</div>
				)}
			</CardContent>
		</Card>
	);
}
