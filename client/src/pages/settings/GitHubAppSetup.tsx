import { ArrowUpRight, Clock3, RefreshCw } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Checkbox } from "@/components/ui/checkbox";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { GitHubCredentialRemoval } from "./GitHubCredentialRemoval";
import { GitHubHelp } from "./GitHubHelp";
import { GitHubResourceSelect } from "./GitHubResourceSelect";
import {
	getGitAppSetup,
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
	connectedWithApp,
	hidden = false,
	migratingRepository,
	purpose = "workspace",
	sourceOrganizationId = null,
	resumeSourceScope,
	initialSetup,
	onPurposeDetected,
	onSourceScopeDetected,
}: {
	onReady: (setupId: string, repository: GitAppRepository) => void;
	onMigrated: () => void;
	onRepositoryReset?: () => void;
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
	const [connectionName, setConnectionName] = useState("");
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
			setInstallation("");
			setRepository("");
			setVerifiedRepository("");
			onRepositoryReset?.();
		});
	}

	async function authorize(setupId: string) {
		const { authorization_url } = await authorizeGitApp(setupId);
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
				...(purpose === "solution"
					? {
							organization_id: sourceOrganizationId,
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
					...(purpose === "solution"
						? {
								organization_id: sourceOrganizationId,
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
	if (hidden || (connectedWithApp && !error)) return null;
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

	return (
		<section aria-label="GitHub App Setup" className="@container space-y-4">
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
				<div className="space-y-2 rounded-md border bg-muted/25 px-4 py-3">
					<div
						role="status"
						className="flex flex-wrap items-center gap-x-3 gap-y-2"
					>
						<span className="font-medium [overflow-wrap:anywhere]">
							{activeSetup.app_name ?? "App Registration"}
						</span>
						<Badge variant={expired ? "warning" : "secondary"}>
							{expired && <Clock3 aria-hidden="true" />}
							{expired
								? "Setup Expired"
								: setupLabels[activeSetup.stage]}
						</Badge>
					</div>
					{expired && (
						<p className="text-sm text-muted-foreground">
							Remove the expired draft to start again. You can
							reuse the App if GitHub already registered it.
						</p>
					)}
				</div>
			)}
			{canChooseMethod &&
				!setupReadFailed &&
				!connectedWithApp &&
				(!pending || !!activeSetup) && (
					<div className="space-y-4">
						{purpose === "solution" && (
							<div className="space-y-1">
								<div className="flex items-center gap-2">
									<Switch
										id={fieldsId + "-write"}
										checked={allowWrite}
										onCheckedChange={setAllowWrite}
										disabled={pending}
									/>
									<Label htmlFor={fieldsId + "-write"}>
										Allow Workspace Sync
									</Label>
								</div>
								<p className="text-sm text-muted-foreground">
									Workspace Sync needs write access. Solutions
									only read the repositories you select.
								</p>
							</div>
						)}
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
							<Label htmlFor={methodId}>Setup Method</Label>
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
								onChange={(value) =>
									setManual(value === "existing")
								}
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
										label: "Use Existing App",
									},
								]}
							/>
						</div>
						{manual ? (
							<fieldset disabled={pending} className="space-y-4">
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
									className="space-y-4"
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
										<div className="mt-3 space-y-2">
											<div className="flex items-center gap-2.5">
												<Checkbox
													id={`${fieldsId}-public`}
													checked={isPublic}
													onCheckedChange={(value) =>
														setPublic(
															value === true,
														)
													}
												/>
												<Label
													htmlFor={`${fieldsId}-public`}
												>
													Allow Installation on Other
													GitHub Accounts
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
												<div className="flex items-center gap-2.5">
													<Checkbox
														id={`${fieldsId}-workflows`}
														checked={workflows}
														onCheckedChange={(
															value,
														) =>
															setWorkflows(
																value === true,
															)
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
									<div className="flex flex-wrap items-center justify-end gap-3 border-t pt-4">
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
			{activeSetup?.app_name && !expired && (
				<div className="space-y-3">
					{authorizationRequired ? (
						<p className="text-sm text-muted-foreground">
							Authorize with your GitHub account so Bifrost can
							verify which installations and repositories you can
							access.
						</p>
					) : installationRequired ? (
						<p className="text-sm text-muted-foreground">
							In GitHub, install the App and grant access to the
							repositories you want to use. Return here and
							refresh the installations.
						</p>
					) : null}
					<div className="flex flex-wrap items-center gap-2">
						{!authorizationRequired && activeSetup.install_url && (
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
								>
									{installationRequired
										? "Install App on GitHub"
										: "Manage Access on GitHub"}
									<ArrowUpRight aria-hidden="true" />
								</a>
							</Button>
						)}
						{!authorizationRequired && (
							<Button
								variant="outline"
								disabled={pending}
								onClick={() =>
									void perform(async () => {
										const current =
											await refreshGitAppInstallations(
												activeSetup.setup_id,
											);
										setInstallation("");
										setRepository("");
										setVerifiedRepository("");
										onRepositoryReset?.();
										showSetup(current);
									})
								}
							>
								<RefreshCw aria-hidden="true" /> Refresh
								Installations
							</Button>
						)}
						<Button
							variant={
								authorizationRequired ? "default" : "ghost"
							}
							disabled={pending}
							onClick={() =>
								void perform(() =>
									authorize(activeSetup.setup_id),
								)
							}
						>
							{authorizationRequired
								? "Authorize With GitHub"
								: "Authorize Again"}
							<ArrowUpRight aria-hidden="true" />
						</Button>
					</div>
				</div>
			)}
			{!expired && canPickRepository && setup && (
				<div className="space-y-3">
					<div className="grid gap-4 @lg:grid-cols-2">
						<div className="space-y-2">
							<Label htmlFor={`${fieldsId}-installation`}>
								Installation
							</Label>
							<GitHubResourceSelect
								id={`${fieldsId}-installation`}
								value={installation}
								placeholder="Select an Installation"
								disabled={pending}
								options={setup.installations.map((item) => ({
									value: String(item.id),
									label: item.account,
								}))}
								onChange={(value) => {
									setInstallation("");
									setRepository("");
									setVerifiedRepository("");
									onRepositoryReset?.();
									void perform(async () => {
										showSetup(
											await listGitAppRepositories(
												setup.setup_id,
												Number(value),
											),
										);
										setInstallation(value);
									});
								}}
							/>
						</div>
						<div className="space-y-2">
							<Label htmlFor={`${fieldsId}-repository`}>
								Repository
							</Label>
							<GitHubResourceSelect
								id={`${fieldsId}-repository`}
								value={repository}
								placeholder="Select a Repository"
								disabled={pending || !installation}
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
					</div>
					{installation && !setup.repositories.length && (
						<p className="text-sm text-muted-foreground">
							Give the App access to a repository on GitHub, then
							refresh installations and choose the account again.
						</p>
					)}
					{purpose === "solution" && (
						<div className="space-y-2">
							<Label htmlFor={fieldsId + "-connection"}>
								Connection Name
							</Label>
							<Input
								id={fieldsId + "-connection"}
								value={connectionName}
								maxLength={100}
								disabled={pending}
								placeholder={setup.app_name ?? "GitHub"}
								onChange={(event) =>
									setConnectionName(event.target.value)
								}
							/>
						</div>
					)}
					{!selectedRepository && (
						<div className="flex justify-end">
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
												purpose === "solution"
													? connectionName.trim() ||
															undefined
													: undefined,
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
									? "Save Connection"
									: migratingRepository
										? "Switch to GitHub App"
										: "Use Selected Repository"}
							</Button>
						</div>
					)}
				</div>
			)}
			{activeSetup && (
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
