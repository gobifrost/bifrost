import type { components } from "@/lib/v1";
import {
	Collapsible,
	CollapsibleTrigger,
	CollapsibleContent,
} from "@/components/ui/collapsible";
import { useLayoutEffect, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
	DropdownMenu,
	DropdownMenuTrigger,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuSeparator,
} from "@/components/ui/dropdown-menu";
import {
	Building2,
	ChevronDown,
	ExternalLink,
	Ellipsis,
	FolderGit2,
	Pencil,
	Unplug,
	ShieldOff,
	Globe,
	Plug,
	Plus,
	Settings,
	Webhook,
	X,
} from "lucide-react";
import { useOrganizations } from "@/hooks/useOrganizations";
import { useOrganizationName } from "@/hooks/useOrganizationName";
import { useAuth } from "@/contexts/AuthContext";
import { OrganizationSelect } from "@/components/forms/OrganizationSelect";
import {
	AlertDialog,
	AlertDialogContent,
	AlertDialogHeader,
	AlertDialogTitle,
	AlertDialogDescription,
	AlertDialogFooter,
	AlertDialogCancel,
	AlertDialogAction,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardContent } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { GitHubTokenSwitch } from "./GitHubTokenSwitch";
import { GitHubHelp } from "./GitHubHelp";
import { GitHubCredentialRemoval } from "./GitHubCredentialRemoval";
import { GitHubAppSetup } from "./GitHubAppSetup";
import { Github } from "@/components/icons/GithubIcon";
import {
	configureGitAppWebhook,
	getInstallationSettings,
	gitAppInstallationUrl,
	disconnectSolutionGitSource,
	listGitHubConnections,
	renameGitHubConnection,
	removeSolutionGitSource,
	reuseSolutionGitApp,
	authorizeGitApp,
	openGitAppAuthorization,
	saveSolutionToken,
	type GitAppSetup,
	type SolutionGitSource,
} from "@/services/githubGitApp";

export function useGitHubConnections(scope?: string | null, enabled = true) {
	return useQuery({
		enabled,
		retry: false,
		queryKey: ["github-connections"],
		queryFn: () => listGitHubConnections(),
		refetchOnMount: "always",
		refetchOnWindowFocus: false,
		select: (data) =>
			scope === undefined
				? data
				: {
						...data,
						connections: data.connections.filter(
							(c) => c.organization_id === scope,
						),
					},
	});
}

function focusSetup(heading: HTMLHeadingElement | null) {
	heading?.focus();
}
export function GitHubConnections({
	children,
	onLoadingChange,
	callbackPending = false,
	connectedSourceId,
	callbackSetup,
	requestedScope,
	open,
	setOpen,
	tokenRepo,
	initialAuth,
	onClose,
}: {
	children?: React.ReactNode;
	onLoadingChange?: (busy: boolean) => void;
	callbackPending?: boolean;
	connectedSourceId?: string | null;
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
	const sources = useGitHubConnections(undefined, !callbackPending);
	const checking = callbackPending || sources.isFetching || sources.isPending;
	const inventory = checking || sources.isError ? undefined : sources.data;
	const [expanded, setExpanded] = useState<string[] | null>(null);
	const { data: organizations, isFetching: orgsLoading } = useOrganizations();
	const [historyLoading, setHistoryLoading] = useState(false);
	useLayoutEffect(() => {
		onLoadingChange?.(!!orgsLoading || historyLoading);
		return () => onLoadingChange?.(false);
	}, [orgsLoading, historyLoading, onLoadingChange]);
	const orgName = useOrganizationName(organizations);
	const cache = useQueryClient();
	const access = inventory?.access;
	function accessIssue(c: SolutionGitSource) {
		if (!c.enabled || c.auth_kind === "pat") return null;
		const current = access?.[c.id];
		if (!current || current.status === "unverified")
			return "Access Unverified";
		if (current.status === "revoked") return "Access Revoked";
		if (
			[
				c.workspace_repository,
				...(c.solution_bindings ?? []).map((b) => b.repository),
			].some(
				(name) =>
					name &&
					!c.repositories.some(
						(r) => r.full_name.toLowerCase() === name.toLowerCase(),
					),
			)
		)
			return "Repository Access Lost";
		if (c.can_write && current.contents !== "write")
			return "Write Access Lost";
		return null;
	}
	useEffect(() => {
		let frame = 0;
		function refreshOnReturn() {
			if (document.visibilityState !== "visible" || frame) return;
			frame = requestAnimationFrame(() => {
				frame = 0;
				for (const queryKey of [
					["github-connections"],
					["get", "/api/github/config"],
					["get", "/api/github/repositories"],
				]) {
					void cache.refetchQueries(
						{ queryKey, type: "active" },
						{ cancelRefetch: false },
					);
				}
			});
		}
		window.addEventListener("focus", refreshOnReturn);
		document.addEventListener("visibilitychange", refreshOnReturn);
		return () => {
			window.removeEventListener("focus", refreshOnReturn);
			document.removeEventListener("visibilitychange", refreshOnReturn);
			cancelAnimationFrame(frame);
		};
	}, [cache]);
	const groups = new Map<
		string,
		{
			key: string;
			name: string;
			scope: string | null;
			connections: SolutionGitSource[];
		}
	>();
	for (const connection of inventory?.connections ?? []) {
		const appId = connection.app_id;
		const key =
			connection.auth_kind === "app" && appId != null
				? `app:${appId}:scope:${connection.organization_id ?? "global"}`
				: `source:${connection.id}`;
		const group = groups.get(key);
		if (group) {
			group.connections.push(connection);
			continue;
		}
		groups.set(key, {
			key,
			name:
				connection.auth_kind === "pat"
					? (connection.name ?? "Personal Access Token")
					: connection.app_name,
			scope: connection.organization_id,
			connections: [connection],
		});
	}
	const connectionGroups = Array.from(groups.values());
	const openGroups =
		expanded ??
		connectionGroups
			.filter(
				(group) =>
					group.connections.some((c) => c.id === connectedSourceId) ||
					inventory?.installations?.[
						String(group.connections[0].app_id)
					]?.some(
						(a) =>
							!group.connections.some(
								(c) => c.installation_id === a.id,
							),
					),
			)
			.map((group) => group.key);

	const [syncSource, setSyncSource] = useState<SolutionGitSource | null>(
		null,
	);
	const [draft, setDraft] = useState<GitAppSetup | null>(
		callbackSetup ?? null,
	);
	const existingDraftSource = draft?.app_id
		? inventory?.connections.find(
				(c) =>
					c.enabled &&
					c.auth_kind === "app" &&
					c.app_id === draft.app_id &&
					c.organization_id ===
						(draft.source_organization_id ?? null),
			)
		: undefined;
	const needsRepair =
		!!syncSource &&
		!!inventory?.installations?.[String(syncSource.app_id)] &&
		inventory.connections.some(
			(c) =>
				c.app_id === syncSource.app_id &&
				c.organization_id === syncSource.organization_id &&
				c.enabled &&
				!c.webhook_enabled,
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
				<div className="flex min-w-0 items-center justify-between gap-2">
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
						className="shrink-0"
						aria-label={open ? "Close Setup" : "Add Connection"}
						title={open ? "Close Setup" : "Add Connection"}
						variant="outline"
						size="sm"
						disabled={pending}
						onClick={() => {
							if (open) close();
							else {
								setDraft(null);
								setWebhookSource(null);
								setWebhookSecret("");
								setWebhookUrl(null);
								setUsingToken(false);
								setOpen(true);
							}
						}}
					>
						{open ? <X /> : <Plus />}
						<span className="hidden @sm/card-header:inline">
							{open ? "Close Setup" : "Add Connection"}
						</span>
					</Button>
				</div>
			</CardHeader>
			<CardContent className="space-y-4">
				{error && !removing && (
					<p role="alert" className="text-sm text-destructive">
						{error}
					</p>
				)}
				{!checking && sources.error && (
					<p role="alert" className="text-sm text-destructive">
						{sources.error.message}
					</p>
				)}
				{checking && !onLoadingChange && (
					<p role="status">Checking GitHub access…</p>
				)}
				{!checking &&
					!sources.isError &&
					!connectionGroups.length &&
					!tokenRepo &&
					!open && (
						<p className="text-sm text-muted-foreground">
							No saved connections.
						</p>
					)}
				{!checking && tokenRepo && (
					<div className="flex flex-wrap items-center gap-2 text-sm">
						<strong>Personal Access Token</strong>
						<Badge variant="outline">{orgName(home)}</Badge>
						<Badge variant="secondary">Workspace Only</Badge>
						<span className="[overflow-wrap:anywhere]">
							{tokenRepo}
						</span>
					</div>
				)}
				<div className="space-y-3 empty:hidden">
					{connectionGroups.map((group) => {
						const registration =
							group.connections.find(
								(c) =>
									c.auth_kind === "app" &&
									c.enabled &&
									!c.workspace_bound,
							) ??
							group.connections.find(
								(c) => c.auth_kind === "app" && c.enabled,
							);
						const installed =
							registration &&
							inventory?.installations?.[
								String(registration.app_id)
							];
						const additional =
							installed?.filter(
								(a) =>
									!group.connections.some(
										(c) => c.installation_id === a.id,
									),
							) ?? [];
						const count =
							installed?.length ?? group.connections.length;
						const missingHook =
							!!installed &&
							group.connections.some(
								(c) => c.enabled && !c.webhook_enabled,
							);
						return (
							<Collapsible
								key={group.key}
								open={openGroups.includes(group.key)}
								onOpenChange={(value) =>
									setExpanded(
										value
											? [...openGroups, group.key]
											: openGroups.filter(
													(k) => k !== group.key,
												),
									)
								}
								role="group"
								aria-label={`${group.name} · ${orgName(group.scope)}`}
								className="min-w-0"
							>
								<div className="flex items-center gap-1">
									<CollapsibleTrigger className="group/app flex min-w-0 flex-1 items-center gap-3 rounded-md py-2 text-left hover:bg-muted/30 focus-visible:ring-2 focus-visible:ring-ring">
										<span className="shrink-0 rounded-md bg-primary/10 p-2 text-primary">
											<Github
												className="size-5"
												aria-hidden="true"
											/>
										</span>
										<span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1 [overflow-wrap:anywhere]">
											<span className="flex flex-wrap items-center gap-x-2 gap-y-1 font-medium">
												{group.name}
												{Array.from(
													new Set(
														group.connections.map(
															accessIssue,
														),
													),
												).map(
													(issue) =>
														issue && (
															<Badge
																key={issue}
																variant="warning"
															>
																{issue}
															</Badge>
														),
												)}
												{group.connections.every(
													(c) => !c.enabled,
												) && (
													<Badge variant="warning">
														Disconnected
													</Badge>
												)}
											</span>
											<span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
												<span
													className="inline-flex items-center gap-1"
													data-pii
												>
													{group.scope ? (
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
													{orgName(group.scope)}
												</span>
												{group.connections[0]
													.auth_kind !== "pat" && (
													<span className="inline-flex items-center gap-1 text-info">
														{installed === null
															? "Installations Unverified"
															: count === 1
																? "1 Installation"
																: count +
																	" Installations"}
														<ChevronDown
															aria-hidden="true"
															className="size-3.5 shrink-0 transition-transform motion-reduce:transition-none group-data-[state=open]/app:rotate-180"
														/>
													</span>
												)}
											</span>
											{group.connections.length === 1 &&
												group.connections[0].name &&
												group.connections[0].name !==
													group.name &&
												group.connections[0].name !==
													group.connections[0]
														.installation_account && (
													<span className="block text-sm text-muted-foreground">
														{
															group.connections[0]
																.name
														}
													</span>
												)}
										</span>
										{group.connections[0].auth_kind ===
											"pat" && (
											<ChevronDown
												aria-hidden="true"
												className="size-3.5 shrink-0 transition-transform motion-reduce:transition-none group-data-[state=open]/app:rotate-180"
											/>
										)}
									</CollapsibleTrigger>

									{registration && (
										<DropdownMenu>
											<DropdownMenuTrigger asChild>
												<Button
													size="icon-sm"
													variant="ghost"
													className="size-9 text-muted-foreground hover:text-foreground"
													disabled={pending}
													title="Manage Connection"
													aria-label={`Manage connection for ${group.name} · ${orgName(group.scope)}`}
												>
													<Settings />
												</Button>
											</DropdownMenuTrigger>
											<DropdownMenuContent
												sideOffset={16}
												align="end"
												className="w-60"
											>
												<DropdownMenuItem
													onSelect={() =>
														void perform(
															async () => {
																const setup =
																	await reuseSolutionGitApp(
																		group.scope,
																		registration.workspace_bound
																			? undefined
																			: registration.id,
																	);
																window.location.assign(
																	await gitAppInstallationUrl(
																		setup,
																	),
																);
															},
														)
													}
												>
													<Plus />
													Add Installation
												</DropdownMenuItem>
												<DropdownMenuSeparator />
												<DropdownMenuItem asChild>
													<a
														target="_blank"
														rel="noreferrer"
														href="https://github.com/settings/apps/authorizations"
													>
														<ShieldOff />
														Revoke Authorization
													</a>
												</DropdownMenuItem>
											</DropdownMenuContent>
										</DropdownMenu>
									)}
								</div>
								<CollapsibleContent>
									<div className="space-y-1 pl-2 sm:pl-12">
										{additional.map((a) => (
											<div
												key={a.id}
												className="flex min-h-9 items-center justify-between gap-2 pr-10 text-sm"
											>
												<strong>{a.account}</strong>
												<Badge variant="outline">
													Authorization Required
												</Badge>
											</div>
										))}
										{group.connections.map((c) => (
											<div
												key={c.id}
												className="space-y-2 py-0.5"
											>
												<div className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-2">
													<AccountDetails
														c={c}
														live={access?.[c.id]}
														issue={accessIssue(c)}
													/>
													{editing === c.id ? (
														<form
															className="col-span-full flex flex-wrap gap-2"
															onSubmit={(
																event,
															) => {
																event.preventDefault();
																void perform(
																	async () => {
																		await renameGitHubConnection(
																			c.id,
																			c.organization_id,
																			name.trim(),
																		);
																		setEditing(
																			null,
																		);
																		await refresh();
																	},
																);
															}}
														>
															<Input
																aria-label="Connection Name"
																aria-describedby={
																	"alias-" +
																	c.id
																}
																value={name}
																maxLength={100}
																onChange={(e) =>
																	setName(
																		e.target
																			.value,
																	)
																}
															/>
															<Button
																size="sm"
																disabled={
																	!name.trim() ||
																	pending
																}
															>
																Save Name
															</Button>
															<Button
																type="button"
																size="sm"
																variant="ghost"
																onClick={() =>
																	setEditing(
																		null,
																	)
																}
															>
																Cancel
															</Button>
															<p
																id={
																	"alias-" +
																	c.id
																}
																className="basis-full text-xs text-muted-foreground"
															>
																This name is
																used in Bifrost
																and the CLI. It
																won’t rename the
																GitHub App or
																account.
															</p>
														</form>
													) : (
														<div className="col-start-2 row-start-1 flex gap-1">
															<DropdownMenu>
																<DropdownMenuTrigger
																	asChild
																>
																	<Button
																		size="icon-sm"
																		variant="ghost"
																		disabled={
																			pending
																		}
																		title="Manage Access"
																		aria-label={`Manage access for ${c.installation_account ?? c.name ?? c.app_name}`}
																	>
																		<Ellipsis />
																	</Button>
																</DropdownMenuTrigger>
																<DropdownMenuContent
																	align="end"
																	className="w-60"
																>
																	{c.auth_kind !==
																		"pat" && (
																		<>
																			{c.enabled && (
																				<DropdownMenuItem
																					onSelect={() =>
																						void perform(
																							async () => {
																								const {
																									url,
																								} =
																									await getInstallationSettings(
																										c.id,
																										c.organization_id,
																									);
																								window.location.assign(
																									url,
																								);
																							},
																						)
																					}
																				>
																					<ExternalLink />
																					Manage
																					on
																					GitHub
																				</DropdownMenuItem>
																			)}
																			{!c.enabled && (
																				<DropdownMenuItem
																					onSelect={() =>
																						void perform(
																							async () => {
																								const setup =
																									await reuseSolutionGitApp(
																										c.organization_id,
																										c.workspace_bound &&
																											!c.workspace_repository
																											? undefined
																											: c.id,
																									);
																								const {
																									authorization_url,
																								} =
																									await authorizeGitApp(
																										setup.setup_id,
																										undefined,
																										true,
																									);
																								openGitAppAuthorization(
																									authorization_url,
																								);
																							},
																						)
																					}
																				>
																					<Github />
																					Reconnect
																					Account
																				</DropdownMenuItem>
																			)}
																		</>
																	)}
																	{!c.workspace_bound && (
																		<>
																			<DropdownMenuItem
																				onSelect={() => {
																					setEditing(
																						c.id,
																					);
																					setName(
																						c.name ??
																							c.app_name,
																					);
																				}}
																			>
																				<Pencil />
																				Rename
																			</DropdownMenuItem>
																			{c.auth_kind !==
																				"pat" &&
																				(!installed ||
																					c.webhook_enabled) &&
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
																							? "Webhook Settings"
																							: "Restore Webhook"}
																					</DropdownMenuItem>
																				)}
																			{c.enabled && (
																				<>
																					<DropdownMenuSeparator />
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
																						<Unplug />
																						Disconnect
																					</DropdownMenuItem>
																				</>
																			)}
																		</>
																	)}
																</DropdownMenuContent>
															</DropdownMenu>
															{!c.workspace_bound &&
																!c.enabled && (
																	<GitHubCredentialRemoval
																		target="source"
																		appName={
																			c.name ??
																			c.app_name
																		}
																		pending={
																			pending
																		}
																		error={
																			error
																		}
																		open={
																			removing ===
																			c.id
																		}
																		onOpenChange={(
																			v,
																		) => {
																			setRemoving(
																				v
																					? c.id
																					: null,
																			);
																			setError(
																				null,
																			);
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
														</div>
													)}
												</div>
											</div>
										))}
										{registration &&
											(additional.length > 0 ||
												missingHook) && (
												<div className="flex flex-wrap items-center justify-between gap-2 pt-2 text-sm">
													<span className="text-muted-foreground">
														{additional.length
															? "Authorize GitHub to use the remaining accounts."
															: "Webhook signing needs repair."}
													</span>
													<Button
														size="sm"
														variant="outline"
														onClick={() =>
															setSyncSource(
																registration,
															)
														}
													>
														{additional.length
															? "Authorize Accounts"
															: "Repair Webhook"}
													</Button>
												</div>
											)}
									</div>
								</CollapsibleContent>
							</Collapsible>
						);
					})}
				</div>
				<AlertDialog
					open={!!syncSource}
					onOpenChange={(v) => {
						if (!v) setSyncSource(null);
					}}
				>
					<AlertDialogContent>
						<AlertDialogHeader>
							<AlertDialogTitle>
								Authorize GitHub Access?
							</AlertDialogTitle>
							<AlertDialogDescription>
								After you authorize {syncSource?.app_name} on
								GitHub, Solutions in{" "}
								{orgName(syncSource?.organization_id ?? null)}{" "}
								can read repositories granted to every
								installation available to your GitHub account.
								Workspace Sync stays unchanged.{" "}
								{needsRepair &&
									"Bifrost will also restore webhook signing for this App. If no saved key remains, it will replace the signing secret on GitHub."}
							</AlertDialogDescription>
						</AlertDialogHeader>
						<AlertDialogFooter>
							<AlertDialogCancel>Cancel</AlertDialogCancel>
							<AlertDialogAction
								onClick={() => {
									if (!syncSource) return;
									void perform(async () => {
										const setup = await reuseSolutionGitApp(
											syncSource.organization_id,
											syncSource.workspace_bound &&
												!syncSource.workspace_repository
												? undefined
												: syncSource.id,
											true,
											needsRepair,
										);
										const { authorization_url } =
											await authorizeGitApp(
												setup.setup_id,
											);
										openGitAppAuthorization(
											authorization_url,
										);
									});
								}}
							>
								Authorize on GitHub
							</AlertDialogAction>
						</AlertDialogFooter>
					</AlertDialogContent>
				</AlertDialog>
				{children}
				{!open && !callbackPending && (
					<GitHubAppSetup
						purpose="solution"
						hideRegistration
						onLoadingChange={setHistoryLoading}
						inventoryPending={!inventory}
						homeScope={home}
						onConnectionSaved={refresh}
						connections={inventory?.connections}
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
						<h4
							className={draft ? "sr-only" : "font-medium"}
							tabIndex={-1}
							ref={focusSetup}
						>
							GitHub App Webhook ·{" "}
							{webhookSource.name ?? webhookSource.app_name} (
							{orgName(webhookSource.organization_id)})
						</h4>
						<p className="text-sm text-muted-foreground">
							{webhookSource.webhook_enabled
								? "A webhook secret is saved. Replace it only when rotating the secret in GitHub."
								: "Bifrost normally configures webhooks during App registration. For this connection, enter the matching secret from your GitHub App settings (at least 20 characters)."}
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
				{open && existingDraftSource && (
					<div className="flex flex-wrap items-center justify-between gap-2 text-sm">
						<p>
							This App is connected. To include other accounts
							where it’s already installed, authorize them on
							GitHub.
						</p>
						<Button
							size="sm"
							variant="outline"
							onClick={() => setSyncSource(existingDraftSource)}
						>
							Authorize Accounts
						</Button>
					</div>
				)}
				{open && !existingDraftSource && (!draft || !!inventory) && (
					<div className="space-y-3">
						<h4
							className={draft ? "sr-only" : "font-medium"}
							tabIndex={-1}
							ref={focusSetup}
						>
							{draft ? (
								<span className="sr-only">
									App Registration
								</span>
							) : (
								"Add Connection"
							)}
						</h4>
						{!draft && (
							<div className="space-y-2">
								<Label htmlFor="connection-org">
									Bifrost Organization
								</Label>
								<OrganizationSelect
									aria-label="Bifrost Organization"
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
										: "Only this organization can use the connection."}
								</p>
							</div>
						)}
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
								onSetupRemoved={close}
								initialSetup={draft}

								connections={inventory?.connections}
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

function AccountDetails({
	c,
	live,
	issue,
}: {
	c: SolutionGitSource;
	live?: components["schemas"]["GitHubConnectionAccess"];
	issue: string | null;
}) {
	const [expanded, setExpanded] = useState(false);
	const bindings = (c.solution_bindings ?? []).map((binding) => ({
		id: binding.id,
		repository: binding.repository,
		label: (
			<a
				className="text-primary underline underline-offset-4"
				href={"/solutions/" + binding.id}
			>
				{binding.name}
			</a>
		),
	}));
	if (c.workspace_repository)
		bindings.unshift({
			id: "workspace",
			repository: c.workspace_repository,
			label: <span>Workspace Sync</span>,
		});
	const verified =
		c.enabled && (c.auth_kind === "pat" || live?.status === "verified");
	const repos = c.repositories;
	const label = !repos.length
		? "No Repositories"
		: live?.selection === "all"
			? "All Repositories"
			: repos.length === 1
				? "1 Repository"
				: repos.length + " Repositories";
	const account =
		c.auth_kind === "pat"
			? (c.name ?? "Personal Access Token")
			: (live?.account ?? c.installation_account ?? c.name ?? c.app_name);
	const visibleRepos = new Set(
		expanded && verified ? repos.map((r) => r.full_name.toLowerCase()) : [],
	);
	return (
		<Collapsible
			className="min-w-0"
			open={expanded}
			onOpenChange={setExpanded}
		>
			<div className="flex min-h-8 flex-wrap items-center gap-x-3 gap-y-1 text-sm">
				<div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
					<strong className="[overflow-wrap:anywhere]">
						{account}
					</strong>
					{verified &&
						(repos.length ? (
							<CollapsibleTrigger asChild>
								<button
									type="button"
									aria-label={label + " for " + account}
									className="group/repos inline-flex min-h-7 cursor-pointer items-center gap-1 rounded-sm text-xs text-info hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
								>
									{label}
									<ChevronDown
										aria-hidden="true"
										className="size-3.5 transition-transform motion-reduce:transition-none group-data-[state=open]/repos:rotate-180"
									/>
								</button>
							</CollapsibleTrigger>
						) : (
							<span className="text-xs text-muted-foreground">
								{label}
							</span>
						))}
				</div>
				<Badge
					className="ml-auto"
					variant={
						!c.enabled
							? "outline"
							: issue
								? "warning"
								: c.can_write
									? "power"
									: "info"
					}
				>
					{!c.enabled
						? "Disconnected"
						: (issue ??
							(c.can_write ? "Read and Write" : "Read Only"))}
				</Badge>
			</div>
			{verified && repos.length > 0 && (
				<CollapsibleContent>
					<ul
						aria-label={"Repositories for " + account}
						className="max-h-40 overflow-auto py-1 text-sm text-muted-foreground"
					>
						{repos.map((repo) => (
							<li
								key={repo.id}
								className="flex items-start gap-2 py-1"
							>
								<FolderGit2
									aria-hidden="true"
									className="mt-0.5 size-4 shrink-0"
								/>
								<div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1 [overflow-wrap:anywhere]">
									<span>{repo.full_name}</span>
									{bindings
										.filter(
											(b) =>
												b.repository.toLowerCase() ===
												repo.full_name.toLowerCase(),
										)
										.map((b) => (
											<span
												key={b.id}
												className="text-xs"
											>
												{b.label}
											</span>
										))}
								</div>
							</li>
						))}
					</ul>
				</CollapsibleContent>
			)}
			{bindings
				.filter((b) => !visibleRepos.has(b.repository.toLowerCase()))
				.map((b) => (
					<p
						key={b.id}
						className="text-xs text-muted-foreground [overflow-wrap:anywhere]"
					>
						{b.label} · {b.repository}
					</p>
				))}
		</Collapsible>
	);
}
