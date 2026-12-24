import { Github } from "@/components/icons/GithubIcon";
import { ArrowUpRight, Building2, Settings2 } from "lucide-react";
import { useEffect, useEffectEvent, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { OrganizationSelect } from "@/components/forms/OrganizationSelect";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

import { Badge } from "@/components/ui/badge";

import { Switch } from "@/components/ui/switch";
import { GitHubRegistrationLink } from "./GitHubRegistrationLink";
import { GitHubCredentialRemoval } from "./GitHubCredentialRemoval";
import { GitHubHelp } from "./GitHubHelp";
import { GitHubResourceSelect } from "./GitHubResourceSelect";
import {
	getGitAppSetup,
	gitAppInstallationUrl,
	saveGitAppConnection,
	deleteGitAppSetup,
	createGitApp,
	reuseSolutionGitApp,
	authorizeGitApp,
	refreshGitAppInstallations,
	listGitAppRepositories,
	selectGitAppRepository,
	takeGitAppCallback,
	completeGitAppCallback,
	submitGitAppManifest,
	openGitAppAuthorization,
	type GitAppSetup,
	type GitAppRepository,
	type SolutionGitSource,
} from "@/services/githubGitApp";

const setupLabels: Record<GitAppSetup["stage"], string> = {
	registration: "Registering App",
	registration_needs_review: "Registration Needs Review",
	authorization: "Authorization Required",
	installation: "Installation Required",
	repository: "Select a Repository",
	ready: "Ready to Connect",
	connected: "Connected",
};

function expiredStatus(setup: GitAppSetup, reconnect: boolean) {
	if (reconnect) return "Authorization Required";
	if (setup.recovery === "replace_credentials") return "Credentials Missing";
	return setup.registration_saved ? "Authorization Paused" : "Setup Expired";
}

export function GitHubAppSetup({
	onReady,
	onMigrated,
	onRepositoryReset,
	onSetupRemoved,
	connectedWithApp,
	hidden = false,
	migratingRepository,
	purpose = "workspace",
	sourceOrganizationId = null,
	resumeSourceScope,
	initialSetup,
	onPurposeDetected,
	onSourceScopeDetected,
	homeScope,
	connections,
	workspaceMode,
	onConnectionSaved,
	hideRegistration,
}: {
	onReady: (setupId: string, repository: GitAppRepository) => void;
	onMigrated: () => void;
	onRepositoryReset?: () => void;
	onSetupRemoved?: () => void;
	connectedWithApp: boolean;
	hidden?: boolean;
	migratingRepository?: string | null;
	purpose?: "workspace" | "solution";
	sourceOrganizationId?: string | null;
	resumeSourceScope?: string | null;
	initialSetup?: GitAppSetup | null;
	onPurposeDetected?: (
		purpose: "workspace" | "solution",
		setup: GitAppSetup,
	) => void;
	homeScope?: string | null;
	connections?: SolutionGitSource[];
	workspaceMode?: boolean;
	onConnectionSaved?: () => void;
	hideRegistration?: boolean;
	onSourceScopeDetected?: (organizationId: string | null) => void;
}) {
	const initialized = useRef<boolean | null>(null);
	const fieldsId = useId();
	const [attempts, setAttempts] = useState<GitAppSetup[]>([]);
	const [setup, setSetup] = useState<GitAppSetup | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [pending, setPending] = useState(true);
	const [setupReadFailed, setSetupReadFailed] = useState(false);
	const [allowWrite, setAllowWrite] = useState(false);
	const [manage, setManage] = useState(false);
	const [showMigration, setShowMigration] = useState<boolean | null>(null);
	const [confirmingRemove, setConfirmingRemove] = useState<string | null>(
		null,
	);
	const [loadedAt, setLoadedAt] = useState<number | null>(null);
	const [owner, setOwner] = useState("");
	const [ownerType, setOwnerType] = useState<"organization" | "user">(
		"organization",
	);
	const [name, setName] = useState("Bifrost Git Sync");
	const [isPublic, setPublic] = useState(false);
	const [workflows, setWorkflows] = useState(false);
	const [recovering, setRecovering] = useState(false);
	const [privateKey, setPrivateKey] = useState<File | null>(null);
	const [clientSecret, setClientSecret] = useState("");
	const [installation, setInstallation] = useState("");
	const [repository, setRepository] = useState("");
	const [verifiedRepository, setVerifiedRepository] = useState("");
	const [workspaceScope, setConnectionScope] = useState(homeScope ?? null);
	const connectionScope =
		purpose === "solution"
			? setup && setup.stage !== "connected"
				? (setup.source_organization_id ?? null)
				: sourceOrganizationId
			: workspaceScope;
	const [refreshing, setRefreshing] = useState(false);
	const [loadingRepositories, setLoadingRepositories] = useState(false);
	const [refreshFailed, setRefreshFailed] = useState(false);
	const returningFromGitHub = useRef(false);
	const [returnPending, setReturnPending] = useState(false);
	const [saved, setSaved] = useState(false);

	function resetSelection() {
		setInstallation("");
		setRepository("");
		setVerifiedRepository("");
		onRepositoryReset?.();
	}

	function acceptAccess(result: GitAppSetup) {
		if (result.stage === "connected") {
			setSaved(true);
			showSetup(null);
			onConnectionSaved?.();
		} else showSetup(result);
	}
	function refreshAccess() {
		if (!setup || pending) return;
		returningFromGitHub.current = false;
		resetSelection();
		setRefreshing(true);
		void perform(async () => {
			try {
				acceptAccess(await refreshGitAppInstallations(setup.setup_id));
				setRefreshFailed(false);
			} catch (error) {
				setLoadedAt(Date.now());
				setRefreshFailed(true);
				throw error;
			} finally {
				setRefreshing(false);
			}
		});
	}

	async function perform(action: () => Promise<void>) {
		setPending(true);
		setError(null);
		try {
			await action();
		} catch (caught) {
			setError(
				caught instanceof Error
					? caught.message
					: "GitHub setup failed.",
			);
		} finally {
			setPending(false);
		}
	}

	function showSetup(next: GitAppSetup | null) {
		setSetup(next);
		setLoadedAt(Date.now());
		setConfirmingRemove(null);
	}

	async function removeSetup() {
		if (!setup || !confirmingRemove) return;
		await perform(async () => {
			await deleteGitAppSetup(confirmingRemove);
			const remaining = attempts.filter(
				(item) => item.setup_id !== confirmingRemove,
			);
			setAttempts(remaining);
			setConfirmingRemove(null);
			if (confirmingRemove !== setup.setup_id) return;
			showSetup(remaining[0] ?? null);
			clearRecovery();
			setManage(false);
			setRefreshFailed(false);
			returningFromGitHub.current = false;
			resetSelection();
			onSetupRemoved?.();
		});
	}

	async function authorize(setupId: string) {
		const { authorization_url } = await authorizeGitApp(setupId);
		resetSelection();
		openGitAppAuthorization(authorization_url);
	}

	function clearRecovery() {
		setRecovering(false);
		setPrivateKey(null);
		setClientSecret("");
	}

	async function replaceCredentials(current: GitAppSetup) {
		if (!privateKey || !clientSecret) return;
		if (privateKey.size > 32768) {
			setError("Choose a private key file smaller than 32 KB.");
			return;
		}
		await perform(async () => {
			const { authorization_url } = await authorizeGitApp(
				current.setup_id,
				{
					private_key: await privateKey.text(),
					client_secret: clientSecret,
				},
			);
			clearRecovery();
			resetSelection();
			openGitAppAuthorization(authorization_url);
		});
	}

	async function registerApp() {
		await perform(async () => {
			submitGitAppManifest(
				await createGitApp({
					owner,
					owner_type: ownerType,
					name,
					public: isPublic,
					workflows:
						(purpose === "workspace" || allowWrite) && workflows,
					purpose,
					allow_workspace_write:
						purpose === "workspace" || allowWrite,
					connect_installations: purpose === "solution",
					...(purpose === "solution"
						? {
								organization_id: connectionScope,
							}
						: {}),
				}),
			);
		});
	}

	const expired =
		setup !== null &&
		loadedAt !== null &&
		setup.stage !== "connected" &&
		new Date(setup.expires_at).getTime() <= loadedAt;

	const onReturn = useEffectEvent(() => {
		if (!setup) {
			if (
				document.visibilityState === "visible" &&
				hideRegistration &&
				!connectedWithApp &&
				initialSetup === undefined
			)
				setReturnPending(true);
			return;
		}
		if (document.visibilityState !== "visible") {
			if (setup.stage === "repository")
				returningFromGitHub.current = true;
			return;
		}
		setLoadedAt(Date.now());
		if (
			returningFromGitHub.current ||
			setup.stage === "installation" ||
			setup.stage === "repository" ||
			setup.stage === "authorization"
		) {
			returningFromGitHub.current = false;
			setReturnPending(true);
		}
	});
	useEffect(() => {
		window.addEventListener("focus", onReturn);
		document.addEventListener("visibilitychange", onReturn);
		return () => {
			window.removeEventListener("focus", onReturn);
			document.removeEventListener("visibilitychange", onReturn);
		};
	}, []);
	const refreshOnReturn = useEffectEvent(() => {
		setReturnPending(false);
		if (
			!setup &&
			hideRegistration &&
			!connectedWithApp &&
			initialSetup === undefined
		) {
			loadSetup();
			return;
		}
		if (
			expired &&
			setup &&
			!setup.recovery &&
			setup.app_id &&
			!connectedWithApp
		) {
			void perform(async () => {
				const latest = await getGitAppSetup(purpose);
				const current =
					latest &&
					[latest, ...(latest.other_setups ?? [])].find(
						(item) => item.setup_id === setup.setup_id,
					);
				if (current) showSetup(current);
			});
			return;
		}
		if (
			!expired &&
			!connectedWithApp &&
			setup &&
			["installation", "repository", "ready", "authorization"].includes(
				setup.stage,
			)
		)
			refreshAccess();
	});
	useEffect(() => {
		if (
			!returnPending ||
			pending ||
			hidden ||
			confirmingRemove ||
			refreshing
		)
			return;
		const frame = window.requestAnimationFrame(refreshOnReturn);
		return () => window.cancelAnimationFrame(frame);
	}, [returnPending, pending, hidden, confirmingRemove, refreshing]);

	function loadSetup() {
		void perform(async () => {
			setSetupReadFailed(false);
			let current: GitAppSetup | null | undefined;
			if (purpose === "workspace") {
				try {
					const callback = await takeGitAppCallback();
					if (callback) {
						current = await completeGitAppCallback(callback);
						// Only a verified, explicitly selected installation can be added.
						const added = current.installations.find(
							(item) => item.id === callback.installation,
						);
						if (
							added &&
							current.purpose === "solution" &&
							current.stage === "repository"
						) {
							const source = await saveGitAppConnection({
								setup_id: current.setup_id,
								installation_id: added.id,
								organization_id:
									current.source_organization_id ?? null,
								name: added.account,
								allow_workspace_write: false,
							});
							current = {
								...current,
								stage: "connected",
								source_id: source.id,
							};
						}
						onPurposeDetected?.(
							current.purpose ?? "workspace",
							current,
						);
						if ((current.purpose ?? "workspace") !== purpose)
							return;
					}
				} catch (caught) {
					setError(
						caught instanceof Error
							? caught.message
							: "GitHub could not complete setup.",
					);
				}
			}
			if (current === undefined && !connectedWithApp) {
				try {
					if (initialSetup !== undefined) current = initialSetup;
					else {
						const latest = await getGitAppSetup(purpose);
						const rows = latest
							? [latest, ...(latest.other_setups ?? [])].filter(
									(item) =>
										item.stage !== "connected" &&
										(resumeSourceScope === undefined ||
											(item.source_organization_id ??
												null) === resumeSourceScope),
								)
							: [];
						setAttempts(rows);
						current = rows[0] ?? null;
					}
				} catch (caught) {
					setSetupReadFailed(true);
					throw caught;
				}
			}
			if (current && (current.purpose ?? "workspace") !== purpose) {
				onPurposeDetected?.(current.purpose ?? "workspace", current);
				return;
			}
			if (current?.purpose === "solution")
				onSourceScopeDetected?.(current.source_organization_id ?? null);
			if (
				(current?.stage === "authorization" ||
					(!initialSetup &&
						(current?.stage === "installation" ||
							current?.stage === "repository"))) &&
				Date.parse(current.expires_at) > Date.now()
			) {
				try {
					acceptAccess(
						await refreshGitAppInstallations(current.setup_id),
					);
					setRefreshFailed(false);
				} catch (caught) {
					showSetup(current);
					setRefreshFailed(true);
					throw caught;
				}
			} else showSetup(current ?? null);
		});
	}

	useEffect(() => {
		if (initialized.current === connectedWithApp) return;
		initialized.current = connectedWithApp;
		loadSetup();
		// This component owns one setup attempt; parent keys start another.
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [connectedWithApp]);

	const activeSetup = setup?.stage !== "connected" ? setup : null;
	const rows = activeSetup
		? attempts.length
			? attempts.map((row) =>
					row.setup_id === activeSetup.setup_id ? activeSetup : row,
				)
			: [activeSetup]
		: [];
	if (
		hidden ||
		(connectedWithApp && !error) ||
		(!activeSetup && !error && (hideRegistration || saved))
	)
		return null;
	const migrationExpanded = showMigration ?? Boolean(activeSetup || error);
	const migrationButton = migratingRepository && (
		<Button
			variant="outline"
			aria-expanded={migrationExpanded}
			onClick={() => setShowMigration(!migrationExpanded)}
		>
			{migrationExpanded ? "Hide App Setup" : "Switch to a GitHub App"}
		</Button>
	);
	if (migratingRepository && !migrationExpanded) return migrationButton;

	const canChooseMethod =
		!expired &&
		(!activeSetup ||
			activeSetup.stage === "registration" ||
			activeSetup.stage === "registration_needs_review");
	const selectedRepository =
		verifiedRepository !== "" && verifiedRepository === repository;
	const canPickRepository =
		setup?.stage === "repository" || setup?.stage === "ready";
	const registrationReview =
		activeSetup?.stage === "registration_needs_review";
	const authorizationRequired = activeSetup?.stage === "authorization";
	const installationRequired = activeSetup?.stage === "installation";
	const needsInstall =
		authorizationRequired &&
		activeSetup.registration_saved &&
		!!activeSetup.install_url &&
		!activeSetup.installations.length &&
		!refreshFailed;
	function statusLabel(current: GitAppSetup) {
		if (refreshing) return "Checking Access";
		if (needsInstall) return "Installation Required";
		if (refreshFailed) return "Access Unverified";
		if (loadingRepositories) return "Loading Repositories…";
		if (canPickRepository && !selectedRepository) return "Authorized";
		return setupLabels[current.stage];
	}
	function markExternalVisit() {
		returningFromGitHub.current = true;
	}
	const directWorkspace =
		purpose === "workspace" &&
		(workspaceMode ||
			migratingRepository ||
			!onConnectionSaved ||
			setup?.stage === "ready");
	const connectWithWrite =
		purpose === "solution" &&
		!!setup?.allow_workspace_write &&
		connectionScope === homeScope;
	function connectAccount(current: GitAppSetup, id: number, account: string) {
		void perform(async () => {
			await saveGitAppConnection({
				setup_id: current.setup_id,
				installation_id: id,
				organization_id: connectionScope,
				name: account,
				allow_workspace_write: connectWithWrite,
			});
			setSaved(true);
			showSetup(null);
			resetSelection();
			onConnectionSaved?.();
		});
	}
	function chooseAccount(current: GitAppSetup, id: number) {
		resetSelection();
		setLoadingRepositories(true);
		void perform(async () => {
			const result = await listGitAppRepositories(current.setup_id, id);
			showSetup(result);
			setInstallation(String(id));
		}).finally(() => setLoadingRepositories(false));
	}

	return (
		<section
			aria-label="GitHub App Setup"
			className="@container min-w-0 space-y-3"
			aria-busy={pending}
		>
			{migrationButton}
			{migrationExpanded && migratingRepository && (
				<p className="text-sm text-muted-foreground">
					Select your current repository ({migratingRepository}) to
					switch how Bifrost authenticates and keep your branch and
					history.
				</p>
			)}
			{error && !confirmingRemove && (
				<p role="alert" className="text-sm text-destructive">
					{error}
				</p>
			)}
			{setupReadFailed && (
				<Button
					variant="outline"
					disabled={pending}
					onClick={loadSetup}
				>
					Retry Loading Setup
				</Button>
			)}
			{pending && !setup && (
				<p role="status" className="text-sm text-muted-foreground">
					Loading GitHub App setup…
				</p>
			)}
			{rows.length > 1 && (
				<h4 className="text-sm font-medium">Pending Connections</h4>
			)}
			{rows.map((next) => {
				const selected = activeSetup?.setup_id === next.setup_id;
				const ended = Date.parse(next.expires_at) <= (loadedAt ?? 0);
				if (selected && !ended) return null;
				const scope =
					next.purpose === "solution"
						? (next.source_organization_id ?? null)
						: (homeScope ?? null);
				const savedApp =
					!next.registration_saved && next.app_id
						? connections?.find(
								(source) =>
									source.app_id === next.app_id &&
									source.enabled &&
									source.organization_id === scope,
							)
						: undefined;
				const reconnect =
					!!savedApp ||
					next.recovery === "reauthorize" ||
					(next.registration_saved && next.stage !== "ready");
				const label = next.app_name ?? "App Registration";
				return (
					<div
						key={next.setup_id}
						role="group"
						aria-label={label}
						className="min-w-0 rounded-lg border bg-muted/20 p-3"
					>
						<div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2 @sm:grid-cols-[minmax(0,1fr)_auto_auto]">
							<div className="flex min-w-0 flex-1 items-center gap-2">
								<Github
									aria-hidden="true"
									className="size-4 shrink-0 text-primary"
								/>
								<div className="min-w-0">
									<div className="text-sm font-medium [overflow-wrap:anywhere]">
										{label}
									</div>
									<div className="text-xs text-muted-foreground">
										{next.purpose === "workspace" &&
											"Workspace Sync · "}
										<span>
											{ended
												? expiredStatus(next, reconnect)
												: setupLabels[next.stage]}
										</span>
									</div>
								</div>
							</div>
							<div className="col-start-1 row-start-2 pl-6 empty:hidden @sm:col-start-2 @sm:row-start-1 @sm:pl-0">
								{!ended ? (
									<Button
										size="sm"
										variant="outline"
										disabled={pending}
										onClick={() => {
											resetSelection();
											clearRecovery();
											setManage(false);
											setRefreshFailed(false);
											setError(null);
											returningFromGitHub.current = false;
											setReturnPending(false);
											showSetup(next);
											if (
												next.stage ===
													"authorization" &&
												Date.parse(next.expires_at) >
													Date.now()
											) {
												void perform(async () =>
													acceptAccess(
														await refreshGitAppInstallations(
															next.setup_id,
														),
													),
												);
											}
										}}
									>
										Continue
									</Button>
								) : reconnect ? (
									<Button
										size="sm"
										variant="outline"
										disabled={pending}
										onClick={() =>
											void perform(async () => {
												const current = savedApp
													? await reuseSolutionGitApp(
															scope,
															savedApp.workspace_bound
																? undefined
																: savedApp.id,
														)
													: next;
												await authorize(
													current.setup_id,
												);
											})
										}
									>
										Reconnect <ArrowUpRight />
									</Button>
								) : next.recovery === "replace_credentials" &&
								  !(recovering && selected) ? (
									<Button
										variant="outline"
										size="sm"
										disabled={pending}
										onClick={() => {
											clearRecovery();
											resetSelection();
											showSetup(next);
											setError(null);
											setRecovering(true);
										}}
									>
										Replace Credentials
									</Button>
								) : null}
							</div>
							<div className="col-start-2 row-start-1 @sm:col-start-3">
								<GitHubCredentialRemoval
									setup={next}
									appName={label}
									target="setup"
									open={confirmingRemove === next.setup_id}
									pending={pending}
									error={error}
									onOpenChange={(open) => {
										setError(null);
										setConfirmingRemove(
											open ? next.setup_id : null,
										);
									}}
									onRemove={() => void removeSetup()}
								/>
							</div>
						</div>
						{ended &&
							!reconnect &&
							(!next.recovery || (selected && recovering)) && (
								<div className="mt-3 space-y-3 text-sm">
									{next.registration_saved ? (
										<p className="text-muted-foreground">
											Your App is saved. A repository
											operation may still be running.
											Reconnect when it finishes.
										</p>
									) : !next.recovery ? (
										<p className="text-muted-foreground">
											Check the App owner’s Developer
											Settings before starting again. This
											setup has no reusable registration.
										</p>
									) : (
										<>
											<p className="text-muted-foreground">
												Bifrost no longer has this App’s
												credentials. You can keep the
												existing App and its
												installations.
											</p>
											<fieldset
												className="space-y-3"
												disabled={pending}
											>
												<p>
													In the App owner’s GitHub
													Developer Settings, generate
													a new private key and client
													secret for this App. You’ll
													authorize access on GitHub
													next.
												</p>

												<GitHubRegistrationLink
													setup={next}
												/>
												<Label
													htmlFor={fieldsId + "-pem"}
												>
													New Private Key (.pem)
												</Label>
												<Input
													id={fieldsId + "-pem"}
													type="file"
													accept=".pem"
													onChange={(event) =>
														setPrivateKey(
															event.target
																.files?.[0] ??
																null,
														)
													}
												/>
												<Label
													htmlFor={
														fieldsId + "-secret"
													}
												>
													New Client Secret
												</Label>
												<Input
													id={fieldsId + "-secret"}
													type="password"
													autoComplete="off"
													value={clientSecret}
													onChange={(event) =>
														setClientSecret(
															event.target.value,
														)
													}
												/>
												<div className="flex flex-wrap gap-2">
													<Button
														size="sm"
														disabled={
															!privateKey ||
															!clientSecret
														}
														onClick={() =>
															void replaceCredentials(
																next,
															)
														}
													>
														Continue to GitHub{" "}
														<ArrowUpRight />
													</Button>
													<Button
														size="sm"
														variant="ghost"
														onClick={clearRecovery}
													>
														Cancel
													</Button>
												</div>
											</fieldset>
										</>
									)}
								</div>
							)}
					</div>
				);
			})}
			{activeSetup && !expired && (
				<div className="min-w-0 rounded-lg border bg-muted/20">
					<div className="flex items-center gap-3 p-4">
						<div className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
							<Github aria-hidden="true" className="size-5" />
						</div>
						<div
							role="status"
							className="flex min-w-0 flex-1 flex-wrap items-center gap-2"
						>
							<span className="font-medium [overflow-wrap:anywhere]">
								{activeSetup.app_name ?? "App Registration"}
							</span>
							<Badge
								variant={
									expired ||
									refreshFailed ||
									authorizationRequired
										? "warning"
										: canPickRepository
											? "success"
											: "secondary"
								}
							>
								{statusLabel(activeSetup)}
							</Badge>
						</div>
						{(manage || registrationReview) && (
							<GitHubCredentialRemoval
								setup={activeSetup}
								appName={activeSetup.app_name ?? "this App"}
								target="setup"
								open={confirmingRemove === activeSetup.setup_id}
								pending={pending}
								error={error}
								onOpenChange={(open) => {
									setError(null);
									setConfirmingRemove(
										open ? activeSetup.setup_id : null,
									);
								}}
								onRemove={() => void removeSetup()}
							/>
						)}
						{!expired && (
							<Button
								size="icon-sm"
								variant="ghost"
								aria-label="Manage GitHub Access"
								aria-expanded={manage}
								onClick={() => setManage(!manage)}
							>
								<Settings2 />
							</Button>
						)}
					</div>
					{!expired &&
						purpose === "workspace" &&
						canPickRepository &&
						!directWorkspace && (
							<div className="space-y-1 px-4 pb-3">
								<Label htmlFor={fieldsId + "-scope"}>
									Bifrost Organization
								</Label>
								<OrganizationSelect
									aria-label="Bifrost Organization"
									id={fieldsId + "-scope"}
									value={connectionScope}
									showGlobal
									disabled={pending}
									onChange={(v) => {
										setConnectionScope(v ?? null);
										resetSelection();
									}}
								/>
							</div>
						)}
					{!expired && purpose === "solution" && hideRegistration && (
						<div className="space-y-1 px-4 pb-3">
							<Label htmlFor={fieldsId + "-saved-scope"}>
								Bifrost Organization
							</Label>
							<OrganizationSelect
								aria-label="Bifrost Organization"
								id={fieldsId + "-saved-scope"}
								value={connectionScope}
								showGlobal
								disabled
								onChange={() => undefined}
							/>
						</div>
					)}
					{!expired &&
						!refreshFailed &&
						!refreshing &&
						activeSetup.installations.length > 0 && (
							<div className="space-y-1 border-t px-4 py-3">
								<p className="text-xs font-medium text-muted-foreground">
									Installed On
								</p>
								{connectWithWrite && (
									<p className="text-sm text-muted-foreground">
										Connecting allows read and write access
										to repositories you approve.
									</p>
								)}
								<ul className="max-h-72 divide-y overflow-auto">
									{activeSetup.installations.map((item) => {
										const existing = connections?.find(
											(c) =>
												c.auth_kind !== "pat" &&
												c.organization_id ===
													connectionScope &&
												c.installation_id === item.id,
										);
										const pick =
											directWorkspace ||
											existing ||
											!onConnectionSaved;
										return (
											<li
												key={item.id}
												className="flex flex-wrap items-center justify-between gap-2 py-2"
											>
												<span className="inline-flex min-w-0 items-center gap-2 text-sm font-medium [overflow-wrap:anywhere]">
													<Building2
														className="size-4 shrink-0 text-info"
														aria-hidden="true"
													/>
													{item.account}
												</span>
												{canPickRepository && (
													<Button
														size="sm"
														variant={
															pick
																? "outline"
																: "default"
														}
														disabled={pending}
														aria-label={
															(pick
																? "Repositories for "
																: "Connect ") +
															item.account
														}
														onClick={() =>
															pick
																? chooseAccount(
																		activeSetup,
																		item.id,
																	)
																: connectAccount(
																		activeSetup,
																		item.id,
																		item.account,
																	)
														}
													>
														{pick
															? "Repositories"
															: "Connect"}
													</Button>
												)}
											</li>
										);
									})}
								</ul>
							</div>
						)}
					{!expired && (manage || refreshFailed) && (
						<div className="flex flex-wrap items-center gap-3 border-t p-4 text-sm">
							<a
								className="text-primary underline"
								href="https://github.com/settings/apps/authorizations"
								target="_blank"
								rel="noreferrer"
								onClick={markExternalVisit}
							>
								Revoke Authorization
							</a>
							{refreshFailed && !authorizationRequired && (
								<Button
									variant="outline"
									size="sm"
									disabled={pending}
									onClick={() =>
										void perform(() =>
											authorize(activeSetup.setup_id),
										)
									}
								>
									Reconnect <ArrowUpRight />
								</Button>
							)}
							<p className="basis-full text-xs text-muted-foreground">
								Authorization session expires{" "}
								{new Date(
									activeSetup.expires_at,
								).toLocaleString()}
							</p>
						</div>
					)}
				</div>
			)}
			{canChooseMethod &&
				!setupReadFailed &&
				!connectedWithApp &&
				(!pending || !!activeSetup) && (
					<div className="space-y-4">
						{registrationReview ? (
							<div className="space-y-2 text-sm">
								<p>
									Registration may have completed. Check the
									App owner’s Developer Settings before
									creating another App.
								</p>
								<RegistrationLinks />
							</div>
						) : (
							<>
								{purpose === "solution" && (
									<p className="text-sm text-muted-foreground">
										Bifrost keeps the encrypted App
										credentials until you remove the
										connection. Authorizing connects the
										installations you can access. Repository
										approvals and Workspace Sync stay
										unchanged.
									</p>
								)}
								<fieldset
									disabled={pending}
									className="min-w-0 space-y-4"
								>
									<div className="grid gap-4 @lg:grid-cols-2">
										<div className="space-y-2">
											<Label
												htmlFor={`${fieldsId}-owner-type`}
											>
												Owner Type
											</Label>
											<GitHubResourceSelect
												id={`${fieldsId}-owner-type`}
												value={ownerType}
												placeholder="Select an Owner Type"
												disabled={pending}
												onChange={(value) =>
													setOwnerType(
														value === "user"
															? "user"
															: "organization",
													)
												}
												options={[
													{
														value: "organization",
														label: "Organization",
													},
													{
														value: "user",
														label: "Personal Account",
													},
												]}
											/>
										</div>
										<div className="space-y-2">
											<Label
												htmlFor={`${fieldsId}-owner`}
											>
												GitHub Owner
											</Label>
											<Input
												id={`${fieldsId}-owner`}
												value={owner}
												onChange={(event) =>
													setOwner(event.target.value)
												}
												placeholder={
													ownerType === "user"
														? "Your GitHub username"
														: "Your GitHub organization"
												}
											/>
										</div>
									</div>
									<div className="space-y-2">
										<div className="flex items-center gap-1">
											<Label htmlFor={`${fieldsId}-name`}>
												App Name
											</Label>
											<GitHubHelp label="Where to Find Your App">
												<p>
													GitHub saves the
													registration under the
													owner’s Developer Settings.
													Installing it on
													repositories is a separate
													step.
												</p>
												<RegistrationLinks />
											</GitHubHelp>
										</div>
										<Input
											id={`${fieldsId}-name`}
											value={name}
											onChange={(event) =>
												setName(event.target.value)
											}
										/>
									</div>
									<details className="rounded-md border bg-muted/20 px-4 py-3">
										<summary className="cursor-pointer text-sm font-medium">
											Advanced Permissions
										</summary>
										<div className="mt-3 space-y-3">
											{purpose === "solution" &&
												connectionScope ===
													homeScope && (
													<div className="space-y-1">
														<div className="flex items-center gap-2">
															<Switch
																id={
																	fieldsId +
																	"-write"
																}
																checked={
																	allowWrite
																}
																onCheckedChange={
																	setAllowWrite
																}
																disabled={
																	pending
																}
															/>
															<Label
																htmlFor={
																	fieldsId +
																	"-write"
																}
															>
																Request
																Repository Write
																Access
															</Label>
														</div>
														<p className="text-sm text-muted-foreground">
															Required for
															Workspace Sync.
															Solutions only need
															read access.
														</p>
													</div>
												)}

											<div className="grid grid-cols-[auto_1fr_auto] items-center gap-2.5">
												<Switch
													id={`${fieldsId}-public`}
													checked={isPublic}
													onCheckedChange={setPublic}
												/>
												<Label
													htmlFor={`${fieldsId}-public`}
												>
													Allow Installation on Other
													GitHub Accounts (Public App)
												</Label>
												<GitHubHelp label="About App Visibility">
													Enable this only if you need
													to install the App on a
													GitHub account other than
													its owner. This makes the
													App installable by other
													accounts. Public Solution
													repositories already work
													without an App.
												</GitHubHelp>
											</div>
											{(purpose === "workspace" ||
												allowWrite) && (
												<div className="grid grid-cols-[auto_1fr_auto] items-center gap-2.5">
													<Switch
														id={`${fieldsId}-workflows`}
														checked={workflows}
														onCheckedChange={
															setWorkflows
														}
													/>
													<Label
														htmlFor={`${fieldsId}-workflows`}
													>
														Allow Changes to GitHub
														Actions Workflow Files
													</Label>
													<GitHubHelp label="About GitHub Actions Permission">
														Enable this if Workspace
														Sync needs to push
														changes to files in
														.github/workflows.
													</GitHubHelp>
												</div>
											)}
										</div>
									</details>
									<div className="flex flex-wrap items-center justify-end gap-3 border-t pt-4 [&>button]:w-full @sm:[&>button]:w-auto">
										<Button
											disabled={
												pending ||
												!owner.trim() ||
												!name.trim()
											}
											onClick={() => void registerApp()}
										>
											Create GitHub App{" "}
											<ArrowUpRight aria-hidden="true" />
										</Button>
									</div>
								</fieldset>
							</>
						)}
					</div>
				)}
			{activeSetup && !expired && (
				<>
					{refreshFailed && (
						<Button
							disabled={pending}
							variant="outline"
							onClick={refreshAccess}
						>
							Try Again
						</Button>
					)}
					{authorizationRequired && (
						<Button
							disabled={pending}
							onClick={() =>
								void perform(async () => {
									if (needsInstall)
										window.location.assign(
											await gitAppInstallationUrl(
												activeSetup,
											),
										);
									else await authorize(activeSetup.setup_id);
								})
							}
						>
							{needsInstall
								? "Install & Authorize"
								: "Authorize With GitHub"}{" "}
							<ArrowUpRight />
						</Button>
					)}
					{installationRequired && !refreshFailed && (
						<p className="text-sm text-muted-foreground">
							No installations are visible to your account.
						</p>
					)}
					{activeSetup.install_url &&
						(installationRequired ||
							(manage && !authorizationRequired)) && (
							<Button
								asChild
								variant={
									installationRequired ? "default" : "outline"
								}
							>
								<a
									href={activeSetup.install_url}
									target="_blank"
									rel="noreferrer"
									onClick={markExternalVisit}
								>
									{activeSetup.installations.length
										? "Install on Another Account"
										: "Install App on GitHub"}{" "}
									<ArrowUpRight />
								</a>
							</Button>
						)}
				</>
			)}
			{!expired &&
				canPickRepository &&
				setup &&
				!refreshFailed &&
				!refreshing &&
				installation && (
					<div className="space-y-3">
						<div className="space-y-2">
							<Label htmlFor={fieldsId + "-repository"}>
								Repository
							</Label>
							<GitHubResourceSelect
								id={fieldsId + "-repository"}
								value={repository}
								placeholder="Select a Repository"
								disabled={pending || !setup.repositories.length}
								options={setup.repositories.map((item) => ({
									value: String(item.id),
									label: item.full_name,
									detail: item.private
										? "Private"
										: undefined,
								}))}
								onChange={(value) => {
									setRepository(value);
									setVerifiedRepository("");
									onRepositoryReset?.();
								}}
							/>
						</div>
						{!setup.repositories.length && (
							<p className="text-sm text-muted-foreground">
								No repositories are available. Check access on
								GitHub or choose another account.
							</p>
						)}
						{!selectedRepository && (
							<div className="flex justify-end [&>button]:w-full @sm:[&>button]:w-auto">
								<Button
									disabled={
										pending || !installation || !repository
									}
									onClick={() =>
										void perform(async () => {
											const current =
												await selectGitAppRepository(
													setup.setup_id,
													Number(installation),
													Number(repository),
													undefined,
												);
											showSetup(current);
											if (current.stage === "connected")
												onMigrated();
											else {
												const selected =
													current.repositories.find(
														(item) =>
															item.id ===
															Number(repository),
													);
												if (selected) {
													setVerifiedRepository(
														repository,
													);
													onReady(
														current.setup_id,
														selected,
													);
												}
											}
										})
									}
								>
									{purpose === "solution"
										? "Approve Repository"
										: migratingRepository
											? "Switch to GitHub App"
											: "Use Selected Repository"}
								</Button>
							</div>
						)}
					</div>
				)}
		</section>
	);
}

function RegistrationLinks() {
	return (
		<p className="flex flex-wrap gap-x-3 gap-y-1 text-sm">
			<a
				className="text-primary underline underline-offset-4"
				href="https://github.com/settings/apps"
				target="_blank"
				rel="noreferrer"
			>
				Personal App Registrations
			</a>
			<a
				className="text-primary underline underline-offset-4"
				href="https://github.com/settings/organizations"
				target="_blank"
				rel="noreferrer"
			>
				Organization Settings
			</a>
		</p>
	);
}
