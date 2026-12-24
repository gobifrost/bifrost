import { Github } from "@/components/icons/GithubIcon";
import { ArrowUpRight, Clock3, Building2, Settings2 } from "lucide-react";
import { useEffect, useEffectEvent, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { OrganizationSelect } from "@/components/forms/OrganizationSelect";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";

import { Switch } from "@/components/ui/switch";
import { GitHubCredentialRemoval } from "./GitHubCredentialRemoval";
import { GitHubHelp } from "./GitHubHelp";
import { GitHubResourceSelect } from "./GitHubResourceSelect";
import {
	getGitAppSetup,
	saveGitAppConnection,
	deleteGitAppSetup,
	createGitApp,
	configureExistingGitApp,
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
	const methodId = useId();
	const [setup, setSetup] = useState<GitAppSetup | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [pending, setPending] = useState(true);
	const [setupReadFailed, setSetupReadFailed] = useState(false);
	const [allowWrite, setAllowWrite] = useState(false);
	const [manage, setManage] = useState(false);
	const [showMigration, setShowMigration] = useState<boolean | null>(null);
	const [confirmingRemove, setConfirmingRemove] = useState(false);
	const [loadedAt, setLoadedAt] = useState<number | null>(null);
	const [owner, setOwner] = useState("");
	const [ownerType, setOwnerType] = useState<"organization" | "user">(
		"organization",
	);
	const [name, setName] = useState("Bifrost Git Sync");
	const [isPublic, setPublic] = useState(false);
	const [workflows, setWorkflows] = useState(false);
	const [manual, setManual] = useState(false);
	const [appId, setAppId] = useState("");
	const [clientId, setClientId] = useState("");
	const [privateKey, setPrivateKey] = useState("");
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
		setConfirmingRemove(false);
	}

	async function removeSetup() {
		if (!setup) return;
		await perform(async () => {
			await deleteGitAppSetup(setup.setup_id);
			showSetup(null);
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

	async function verifyApp() {
		await perform(async () => {
			const current = await configureExistingGitApp({
				app_id: Number(appId),
				client_id: clientId,
				private_key: privateKey,
				client_secret: clientSecret,
				purpose,
				allow_workspace_write: purpose === "workspace" || allowWrite,
				connect_installations: purpose === "solution",
				...(purpose === "solution"
					? {
							organization_id: connectionScope,
						}
					: {}),
			});
			setPrivateKey("");
			setClientSecret("");
			showSetup(current);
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
		if (!setup || refreshing) return;
		if (document.visibilityState !== "visible") {
			if (setup.stage === "repository")
				returningFromGitHub.current = true;
			return;
		}
		setLoadedAt(Date.now());
		if (
			returningFromGitHub.current ||
			setup.stage === "installation" ||
			(setup.stage === "repository" && !repository && !installation) ||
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
		if (!returnPending || pending || hidden || confirmingRemove) return;
		const frame = window.requestAnimationFrame(refreshOnReturn);
		return () => window.cancelAnimationFrame(frame);
	}, [returnPending, pending, hidden, confirmingRemove]);

	function loadSetup() {
		void perform(async () => {
			setSetupReadFailed(false);
			let current: GitAppSetup | null | undefined;
			if (purpose === "workspace") {
				try {
					const callback = takeGitAppCallback();
					if (callback) {
						current = await completeGitAppCallback(callback);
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
					current =
						initialSetup !== undefined
							? initialSetup
							: await getGitAppSetup(purpose);
					if (
						current?.purpose === "solution" &&
						resumeSourceScope !== undefined &&
						(current.source_organization_id ?? null) !==
							resumeSourceScope
					)
						current = null;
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
			showSetup(current ?? null);
			if (
				(current?.stage === "authorization" ||
					(current?.stage === "installation" &&
						!initialSetup &&
						purpose === "solution")) &&
				Date.parse(current.expires_at) > Date.now()
			) {
				try {
					acceptAccess(
						await refreshGitAppInstallations(current.setup_id),
					);
				} catch (caught) {
					setRefreshFailed(true);
					throw caught;
				}
			}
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
	function statusLabel(current: GitAppSetup) {
		if (expired) return "Setup Expired";
		if (refreshing) return "Checking Access";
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
			className="@container min-w-0 space-y-4 border-t pt-4"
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
			{activeSetup && (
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
								{expired && <Clock3 aria-hidden="true" />}
								{statusLabel(activeSetup)}
							</Badge>
						</div>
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
					{purpose === "solution" && hideRegistration && (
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
					{expired && (
						<p className="px-4 pb-4 text-sm text-muted-foreground">
							Remove this draft to start again. Saved connections
							and installations on GitHub are unchanged.
						</p>
					)}
					{!expired && (manage || refreshFailed) && (
						<div className="flex flex-wrap items-center gap-3 border-t p-4 text-sm">
							<a
								className="text-primary underline"
								href="https://github.com/settings/installations"
								target="_blank"
								rel="noreferrer"
								onClick={markExternalVisit}
							>
								Personal Installations
							</a>
							<a
								className="text-primary underline"
								href="https://github.com/settings/organizations"
								target="_blank"
								rel="noreferrer"
								onClick={markExternalVisit}
							>
								Organization Settings
							</a>
							<a
								className="text-primary underline"
								href="https://github.com/settings/apps/authorizations"
								target="_blank"
								rel="noreferrer"
								onClick={markExternalVisit}
							>
								Revoke Authorization
							</a>
							{!authorizationRequired && (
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
									Reauthorize Account <ArrowUpRight />
								</Button>
							)}
							<p className="basis-full text-xs text-muted-foreground">
								Setup expires{" "}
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
						{registrationReview && (
							<div className="space-y-2 text-sm">
								<p>
									Registration may have completed. Check the
									account you chose in GitHub. If the App
									exists, use its credentials to resume.
								</p>
								{!manual && <RegistrationLinks />}
							</div>
						)}
						<div className="space-y-2">
							<Label htmlFor={methodId}>
								GitHub App Registration
							</Label>
							<GitHubResourceSelect
								id={methodId}
								value={
									manual
										? "existing"
										: registrationReview
											? ""
											: "new"
								}
								placeholder="Select a Setup Method"
								disabled={pending}
								onChange={(value) => {
									setManual(value === "existing");
									setAllowWrite(false);
									setWorkflows(false);
								}}
								options={[
									...(registrationReview
										? []
										: [
												{
													value: "new",
													label: "Create a New App",
												},
											]),
									{
										value: "existing",
										label: "Import an Unmanaged App",
									},
								]}
							/>
						</div>
						{!registrationReview && (
							<p className="text-sm text-muted-foreground">
								{manual
									? "For a connected App, open its account settings. Only import credentials for an unmanaged App."
									: "Register the App with its owner on GitHub."}
							</p>
						)}
						{purpose === "solution" && !registrationReview && (
							<p className="text-sm text-muted-foreground">
								{manual
									? "After authorization, a single installation connects automatically. If several are available, choose one."
									: "Authorizing connects every installation of this new App visible to your GitHub account."}{" "}
								Repository approvals and Workspace Sync stay
								unchanged.
							</p>
						)}
						{manual ? (
							<fieldset
								disabled={pending}
								className="min-w-0 space-y-4"
							>
								<RegistrationLinks />
								<div className="grid gap-4 @lg:grid-cols-2">
									<div className="space-y-2">
										<Label htmlFor={`${fieldsId}-id`}>
											App ID
										</Label>
										<Input
											id={`${fieldsId}-id`}
											inputMode="numeric"
											value={appId}
											onChange={(event) =>
												setAppId(event.target.value)
											}
										/>
									</div>
									<div className="space-y-2">
										<Label
											htmlFor={`${fieldsId}-client-id`}
										>
											Client ID
										</Label>
										<Input
											id={`${fieldsId}-client-id`}
											value={clientId}
											onChange={(event) =>
												setClientId(event.target.value)
											}
										/>
									</div>
								</div>
								<div className="space-y-2">
									<Label htmlFor={`${fieldsId}-key`}>
										Private Key
									</Label>
									<Textarea
										id={`${fieldsId}-key`}
										className="min-h-24"
										spellCheck={false}
										autoComplete="off"
										value={privateKey}
										onChange={(event) =>
											setPrivateKey(event.target.value)
										}
									/>
								</div>
								<div className="space-y-2">
									<Label htmlFor={`${fieldsId}-secret`}>
										Client Secret
									</Label>
									<Input
										id={`${fieldsId}-secret`}
										type="password"
										autoComplete="off"
										value={clientSecret}
										onChange={(event) =>
											setClientSecret(event.target.value)
										}
									/>
								</div>
								<div className="flex justify-end border-t pt-4">
									<Button
										disabled={
											pending ||
											!appId ||
											!clientId ||
											!privateKey ||
											!clientSecret
										}
										onClick={() => void verifyApp()}
									>
										Verify Existing App
									</Button>
								</div>
							</fieldset>
						) : (
							!registrationReview && (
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
							)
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
								void perform(() =>
									authorize(activeSetup.setup_id),
								)
							}
						>
							Authorize With GitHub <ArrowUpRight />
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
			{activeSetup && (expired || manage || registrationReview) && (
				<div className="flex justify-end border-t pt-3">
					<GitHubCredentialRemoval
						appName={activeSetup.app_name ?? "this App"}
						target="setup"
						open={confirmingRemove}
						pending={pending}
						error={error}
						onOpenChange={(open) => {
							setError(null);
							setConfirmingRemove(open);
						}}
						onRemove={() => void removeSetup()}
					/>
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
