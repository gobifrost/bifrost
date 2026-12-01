import { Github } from "@/components/icons/GithubIcon";
import {
	ArrowUpRight,
	Check,
	Clock3,
	KeyRound,
	Plus,
	RefreshCw,
} from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Checkbox } from "@/components/ui/checkbox";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { GitHubCredentialRemoval } from "./GitHubCredentialRemoval";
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

const setupMethods = [
	{
		existing: false,
		label: "Create a New App",
		description: "Register an App on GitHub.",
		Icon: Plus,
	},
	{
		existing: true,
		label: "Use Existing App",
		description: "Verify an App you already own.",
		Icon: KeyRound,
	},
];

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
	connectedWithApp,
	purpose = "workspace",
	sourceOrganizationId = null,
	initialSetup,
	onPurposeDetected,
	onSourceScopeDetected,
}: {
	onReady: (setupId: string, repository: GitAppRepository) => void;
	onMigrated: () => void;
	connectedWithApp: boolean;
	purpose?: "workspace" | "solution";
	sourceOrganizationId?: string | null;
	initialSetup?: GitAppSetup | null;
	onPurposeDetected?: (
		purpose: "workspace" | "solution",
		setup: GitAppSetup,
	) => void;
	onSourceScopeDetected?: (organizationId: string | null) => void;
}) {
	const initialized = useRef(false);
	const methodId = useId();
	const [setup, setSetup] = useState<GitAppSetup | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [pending, setPending] = useState(false);
	const [confirmingRemove, setConfirmingRemove] = useState(false);
	const [loadedAt, setLoadedAt] = useState<number | null>(null);
	const [owner, setOwner] = useState("");
	const [ownerType, setOwnerType] = useState<"organization" | "user">(
		"organization",
	);
	const [name, setName] = useState(
		purpose === "solution" ? "Bifrost Solutions" : "Bifrost Git Sync",
	);
	const [isPublic, setPublic] = useState(false);
	const [workflows, setWorkflows] = useState(false);
	const [manual, setManual] = useState(false);
	const [appId, setAppId] = useState("");
	const [clientId, setClientId] = useState("");
	const [privateKey, setPrivateKey] = useState("");
	const [clientSecret, setClientSecret] = useState("");
	const [installation, setInstallation] = useState("");
	const [repository, setRepository] = useState("");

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
			onMigrated();
		});
	}

	async function verifyApp() {
		await perform(async () => {
			const current = await configureExistingGitApp({
				app_id: Number(appId),
				client_id: clientId,
				private_key: privateKey,
				client_secret: clientSecret,
				purpose,
				...(purpose === "solution"
					? { organization_id: sourceOrganizationId }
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
					workflows,
					purpose,
					...(purpose === "solution"
						? { organization_id: sourceOrganizationId }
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

	useEffect(() => {
		if (initialized.current) return;
		if (!connectedWithApp) initialized.current = true;
		void perform(async () => {
			const callback = takeGitAppCallback();
			if (connectedWithApp && !callback) return;
			const current = callback
				? await completeGitAppCallback(callback)
				: initialSetup !== undefined
					? initialSetup
					: await getGitAppSetup(purpose);
			if (current && (current.purpose ?? "workspace") !== purpose) {
				onPurposeDetected?.(current.purpose ?? "workspace", current);
				return;
			}
			if (current?.purpose === "solution")
				onSourceScopeDetected?.(current.source_organization_id ?? null);
			showSetup(current);
		});
		// This component owns one setup attempt; parent keys start another.
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [connectedWithApp]);

	if (connectedWithApp)
		return (
			<p className="text-sm text-muted-foreground">
				Git sync uses your GitHub App installation.
			</p>
		);

	const canChooseMethod =
		!expired &&
		(!setup ||
			setup.stage === "registration" ||
			setup.stage === "registration_needs_review" ||
			setup.stage === "connected");

	return (
		<section
			aria-label="GitHub App Setup"
			className="@container overflow-hidden rounded-lg border bg-card"
		>
			<header className="flex items-start gap-3 border-b bg-muted/25 px-4 py-4 @lg:px-6">
				<div className="grid size-10 shrink-0 place-items-center rounded-md border bg-background text-primary">
					<Github className="size-5" aria-hidden="true" />
				</div>
				<div className="min-w-0">
					<h3 className="text-base font-semibold">
						{purpose === "solution"
							? "Authorize Solution Repositories"
							: "Connect With a GitHub App"}
					</h3>
					<p className="mt-1 text-sm text-muted-foreground">
						{purpose === "solution"
							? "Grant read-only access to private repositories for Solution installs and updates."
							: "Connect the repository that will store your workspace files."}
					</p>
				</div>
			</header>
			<div className="space-y-5 p-4 @lg:p-6">
				{error && !confirmingRemove && (
					<p role="alert" className="text-sm text-destructive">
						{error}
					</p>
				)}
				{setup && (
					<div className="rounded-md border bg-muted/25 p-4">
						<div
							role="status"
							className="flex flex-wrap items-center gap-x-3 gap-y-2"
						>
							<span className="[overflow-wrap:anywhere] font-medium">
								{setup.app_name ?? "App Registration"}
							</span>
							<Badge variant={expired ? "warning" : "secondary"}>
								{expired && <Clock3 aria-hidden="true" />}
								{expired
									? "Setup Expired"
									: setupLabels[setup.stage]}
							</Badge>
						</div>
						{expired && (
							<p className="mt-2 text-sm text-muted-foreground">
								This setup expired before it finished. Remove it
								to start again.
							</p>
						)}
					</div>
				)}
				{canChooseMethod && (
					<>
						{setup?.stage === "registration_needs_review" && (
							<p className="text-sm">
								Registration may have completed.{" "}
								<a
									className="underline"
									href="https://github.com/settings/apps"
									target="_blank"
									rel="noreferrer"
								>
									Review Your GitHub Apps
								</a>{" "}
								before starting another registration. Use
								Existing App to recover its credentials.
							</p>
						)}
						<fieldset disabled={pending}>
							<legend className="mb-2 text-sm font-medium">
								Setup Method
							</legend>
							<div className="grid gap-2 @lg:grid-cols-2">
								{setupMethods.map(
									({
										existing,
										label,
										description,
										Icon,
									}) => (
										<label
											key={label}
											className="relative block cursor-pointer has-[:disabled]:cursor-default"
										>
											<input
												type="radio"
												name={methodId}
												checked={manual === existing}
												onChange={() =>
													setManual(existing)
												}
												className="peer sr-only"
												aria-label={label}
											/>
											<span className="flex h-full items-start gap-3 rounded-md border px-3 py-3 text-sm peer-checked:border-primary/60 peer-checked:bg-primary/5 peer-focus-visible:ring-2 peer-focus-visible:ring-ring hover:bg-muted/35">
												<Icon
													className="mt-0.5 size-4 shrink-0 text-primary"
													aria-hidden="true"
												/>
												<span>
													<span className="block font-medium">
														{label}
													</span>
													<span className="mt-0.5 block text-muted-foreground">
														{description}
													</span>
												</span>
												{manual === existing && (
													<Check
														className="ml-auto mt-0.5 size-4 shrink-0 text-primary"
														aria-hidden="true"
													/>
												)}
											</span>
										</label>
									),
								)}
							</div>
						</fieldset>
						{manual ? (
							<div className="space-y-4 border-t pt-5">
								<div className="grid gap-4 @lg:grid-cols-2">
									<div className="space-y-2">
										<Label htmlFor="git-app-id">
											App ID
										</Label>
										<Input
											id="git-app-id"
											inputMode="numeric"
											value={appId}
											onChange={(event) =>
												setAppId(event.target.value)
											}
										/>
									</div>
									<div className="space-y-2">
										<Label htmlFor="git-app-client-id">
											Client ID
										</Label>
										<Input
											id="git-app-client-id"
											value={clientId}
											onChange={(event) =>
												setClientId(event.target.value)
											}
										/>
									</div>
								</div>
								<div className="space-y-2">
									<Label htmlFor="git-app-key">
										Private Key
									</Label>
									<Textarea
										id="git-app-key"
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
									<Label htmlFor="git-app-secret">
										Client Secret
									</Label>
									<Input
										id="git-app-secret"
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
							</div>
						) : (
							setup?.stage !== "registration_needs_review" && (
								<div className="space-y-4 border-t pt-5">
									<div className="grid gap-4 @lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
										<div className="space-y-2">
											<Label htmlFor="git-app-owner">
												GitHub Owner
											</Label>
											<Input
												id="git-app-owner"
												value={owner}
												onChange={(event) =>
													setOwner(event.target.value)
												}
												placeholder="Your organization or username"
											/>
										</div>
										<div className="space-y-2">
											<Label htmlFor="git-app-owner-type">
												Owner Type
											</Label>
											<select
												className="h-10 w-full min-w-0 rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
												id="git-app-owner-type"
												value={ownerType}
												onChange={(event) =>
													setOwnerType(
														event.target
															.value as typeof ownerType,
													)
												}
											>
												<option value="organization">
													Organization
												</option>
												<option value="user">
													Personal Account
												</option>
											</select>
										</div>
									</div>
									<div className="space-y-2">
										<Label htmlFor="git-app-name">
											App Name
										</Label>
										<Input
											id="git-app-name"
											value={name}
											onChange={(event) =>
												setName(event.target.value)
											}
										/>
									</div>
									<fieldset className="space-y-3 rounded-md border bg-muted/25 p-3">
										<legend className="px-1 text-sm font-medium">
											Access Options
										</legend>
										<div className="flex items-start gap-2.5 [&_label]:leading-5 [&_button]:mt-0.5">
											<Checkbox
												id="git-app-public"
												checked={isPublic}
												onCheckedChange={(value) =>
													setPublic(value === true)
												}
											/>
											<Label htmlFor="git-app-public">
												Allow Installation on Other
												GitHub Accounts
											</Label>
										</div>
										{isPublic && (
											<p className="text-sm text-muted-foreground">
												This registers a public App.
												Other accounts can install it;
												Bifrost still requires verified
												access before connecting.
											</p>
										)}
										{purpose === "workspace" && (
											<div className="flex items-start gap-2.5 [&_label]:leading-5 [&_button]:mt-0.5">
												<Checkbox
													id="git-app-workflows"
													checked={workflows}
													onCheckedChange={(value) =>
														setWorkflows(
															value === true,
														)
													}
												/>
												<Label htmlFor="git-app-workflows">
													Allow Updating GitHub
													Actions Workflow Files
												</Label>
											</div>
										)}
										<p className="text-sm text-muted-foreground">
											GitHub will ask you to approve
											Contents
											{purpose === "solution"
												? " read"
												: " read/write"}
											{workflows
												? " and Workflows write"
												: ""}{" "}
											access.
										</p>
									</fieldset>
									<div className="flex justify-end border-t pt-4">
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
								</div>
							)
						)}
					</>
				)}
				{setup?.app_name && setup.stage !== "connected" && !expired && (
					<div className="flex flex-wrap gap-2">
						<Button
							disabled={pending}
							onClick={() =>
								void perform(async () => {
									openGitAppAuthorization(
										(await authorizeGitApp(setup.setup_id))
											.authorization_url,
									);
								})
							}
						>
							Authorize With GitHub{" "}
							<ArrowUpRight aria-hidden="true" />
						</Button>
						{setup.install_url && (
							<Button asChild variant="outline">
								<a href={setup.install_url} rel="noreferrer">
									Install App / Manage Access
								</a>
							</Button>
						)}
						<Button
							variant="ghost"
							disabled={pending}
							onClick={() =>
								void perform(async () => {
									showSetup(
										await refreshGitAppInstallations(
											setup.setup_id,
										),
									);
								})
							}
						>
							<RefreshCw aria-hidden="true" /> Refresh
							Installations
						</Button>
					</div>
				)}
				{!expired && !!setup?.installations?.length && (
					<div className="space-y-3">
						<div className="space-y-2">
							<Label htmlFor="git-app-installation">
								Installation
							</Label>
							<select
								className="h-10 w-full min-w-0 rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
								id="git-app-installation"
								disabled={pending}
								value={installation}
								onChange={(event) => {
									const value = event.target.value;
									setInstallation(value);
									setRepository("");
									if (value)
										void perform(async () => {
											showSetup(
												await listGitAppRepositories(
													setup.setup_id,
													Number(value),
												),
											);
										});
								}}
							>
								<option value="">Select an Installation</option>
								{setup.installations.map((item) => (
									<option key={item.id} value={item.id}>
										{item.account}
									</option>
								))}
							</select>
						</div>
						<div className="space-y-2">
							<Label htmlFor="git-app-repository">
								App Repository
							</Label>
							<select
								className="h-10 w-full min-w-0 rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
								id="git-app-repository"
								disabled={pending || !installation}
								value={repository}
								onChange={(event) =>
									setRepository(event.target.value)
								}
							>
								<option value="">Select a Repository</option>
								{setup.repositories.map((item) => (
									<option key={item.id} value={item.id}>
										{item.full_name}
									</option>
								))}
							</select>
						</div>
						<Button
							disabled={pending || !installation || !repository}
							onClick={() =>
								void perform(async () => {
									const current =
										await selectGitAppRepository(
											setup.setup_id,
											Number(installation),
											Number(repository),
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
										if (selected)
											onReady(current.setup_id, selected);
									}
								})
							}
						>
							Use Selected Repository
						</Button>
					</div>
				)}
				{setup && setup.stage !== "connected" && (
					<div className="flex justify-end border-t pt-3">
						<GitHubCredentialRemoval
							appName={setup.app_name ?? "this App"}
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
			</div>
		</section>
	);
}
