import { getErrorMessage } from "@/lib/api-error";
import { GitHubTokenField } from "./GitHubTokenField";
import type { GitAppSetup } from "@/services/githubGitApp";
import { GitHubAppSetup } from "./GitHubAppSetup";
import { GitHubConnections, useGitHubConnections } from "./GitHubConnections";
import { useAuth } from "@/contexts/AuthContext";
import { prepareWorkspaceConnection } from "@/services/githubGitApp";
import { GitHubResourceSelect } from "./GitHubResourceSelect";
import { GitHubCreateRepositoryDialog } from "./GitHubCreateRepositoryDialog";
import { GitHubDisconnectDialog } from "./GitHubDisconnectDialog";
import { SettingsReadError } from "./SettingsReadError";
import { GitHubConnectionSummary } from "./GitHubConnectionSummary";
import { useEffect, useRef, useState } from "react";
import { useNotificationStore } from "@/stores/notificationStore";
import { useSearchParams } from "react-router-dom";
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
} from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";

import { GitHubHelp } from "./GitHubHelp";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { toast } from "sonner";
import {
	ClipboardCheck,
	FolderGit2,
	GitBranch,
	GitPullRequest,
	Loader2,
	Plus,
} from "lucide-react";
import { Github } from "@/components/icons/GithubIcon";
import {
	useGitHubConfig,
	useGitHubRepositories,
	useCreateGitHubRepository,
	useDisconnectGitHub,
	enqueueGitHubConnect,
	previewGitHubConnect,
	validateGitHubToken,
	listGitHubBranches,
	type GitConnectPreview,
	type GitConnectRequest,
	type GitHubRepoInfo,
	type GitHubBranchInfo,
	type GitHubConfigResponse,
} from "@/hooks/useGitHub";

const strategyChoice =
	"flex min-h-11 cursor-pointer items-center gap-3 rounded-[var(--bf-radius-control)] border border-border/70 p-3 transition-colors motion-reduce:transition-none hover:bg-muted/50 has-[[data-state=checked]]:border-primary has-[[data-state=checked]]:bg-primary/5";

const conflictChoice =
	"flex min-h-11 cursor-pointer items-center gap-2 rounded-[var(--bf-radius-control)] border border-border/70 px-3 py-2 transition-colors motion-reduce:transition-none hover:bg-muted/50 has-[[data-state=checked]]:border-primary has-[[data-state=checked]]:bg-primary/5";

export function GitHub() {
	const [searchParams] = useSearchParams();
	const requestedPurpose = searchParams.get("setup");
	const [usePersonalToken, setUsePersonalToken] = useState<boolean | null>(
		requestedPurpose === "token" ? true : null,
	);
	const headingRef = useRef<HTMLHeadingElement>(null);
	const branchRequest = useRef(0);
	const [branchError, setBranchError] = useState(false);
	const [disconnected, setDisconnected] = useState(false);
	const [config, setConfig] = useState<GitHubConfigResponse | null>(null);
	const [saving, setSaving] = useState(false);
	const [testingToken, setTestingToken] = useState(false);
	const [loadingBranches, setLoadingBranches] = useState(false);
	const [connectionPreview, setConnectionPreview] =
		useState<GitConnectPreview | null>(null);
	const [connectionStrategy, setConnectionStrategy] = useState<
		GitConnectRequest["strategy"] | ""
	>("");
	const [conflictDecisions, setConflictDecisions] = useState<
		Record<string, "local" | "remote">
	>({});
	const [confirmDestructive, setConfirmDestructive] = useState(false);
	const [connectionJob, setConnectionJob] = useState<Awaited<
		ReturnType<typeof enqueueGitHubConnect>
	> | null>(null);
	const connectionStatus = useNotificationStore(
		(state) =>
			state.notifications.find(
				({ id }) => id === connectionJob?.notification_id,
			)?.status,
	);
	const [workspaceLoading, setWorkspaceLoading] = useState(false);
	const [accountsLoading, setAccountsLoading] = useState(false);
	const [appSetupId, setAppSetupId] = useState<string | null>(null);
	const { user } = useAuth();
	const [callbackPending, setCallbackPending] = useState(() =>
		["code", "state", "installation_id", "error"].some((k) =>
			searchParams.has(k),
		),
	);
	// Connections owns the live query. Workspace observes that same response
	// without launching another fetch before the OAuth callback has settled.
	const connections = useGitHubConnections(
		user?.organizationId ?? null,
		false,
	);
	const checking =
		callbackPending || connections.isFetching || connections.isPending;
	const inventory =
		checking || connections.isError ? undefined : connections.data;
	const refreshConnections = connections.refetch;
	const [connectionId, setConnectionId] = useState<string | null>(null);
	const [appKey, setAppKey] = useState("");
	const [preparing, setPreparing] = useState(false);
	const writable = (inventory?.connections ?? []).flatMap((c) => {
		const live = inventory?.access?.[c.id];
		if (
			!c.enabled ||
			!c.can_write ||
			c.workspace_bound ||
			live?.status !== "verified" ||
			live.contents !== "write"
		)
			return [];
		return [
			{
				...c,
				installation_account: live.account ?? c.installation_account,
			},
		];
	});
	const [addingConnection, setAddingConnection] = useState(
		requestedPurpose === "solution" || requestedPurpose === "workspace",
	);
	const [resumedAppSetup, setResumedAppSetup] = useState<GitAppSetup>();
	const apps = new Map(
		writable.map((c) => [String(c.app_id ?? c.id), c.app_name]),
	);
	const accounts = writable.filter(
		(c) => String(c.app_id ?? c.id) === appKey,
	);
	const chosen = accounts.find((c) => c.id === connectionId);
	function resumeAppSetup(
		purpose: "workspace" | "solution",
		setup: GitAppSetup,
	) {
		setResumedAppSetup(setup);
		setCallbackPending(false);
		setAddingConnection(
			purpose === "solution" && setup.stage !== "connected",
		);
		if (setup.stage === "connected") toast.success("GitHub connected.");
	}

	// Form state
	const [token, setToken] = useState("");
	const [tokenValid, setTokenValid] = useState<boolean | null>(null);
	const [tokenError, setTokenError] = useState<string | null>(null);
	const [repositories, setRepositories] = useState<GitHubRepoInfo[]>([]);
	const [branches, setBranches] = useState<GitHubBranchInfo[]>([]);
	const [selectedRepo, setSelectedRepo] = useState<string>("");
	const [selectedBranch, setSelectedBranch] = useState<string>("main");

	// An inventory refresh may remove the selected grant while a preview is open.
	if (
		connectionId &&
		!checking &&
		(!chosen ||
			(selectedRepo &&
				!chosen.repositories.some((r) => r.full_name === selectedRepo)))
	) {
		setConnectionId(null);
		setAppKey("");
		setAppSetupId(null);
		setSelectedRepo("");
		setBranches([]);
		setConnectionPreview(null);
	}
	// Create repo state
	const [showCreateRepo, setShowCreateRepo] = useState(false);
	const [newRepoName, setNewRepoName] = useState("");
	const [newRepoDescription, setNewRepoDescription] = useState("");
	const [newRepoPrivate, setNewRepoPrivate] = useState(true);
	const [creatingRepo, setCreatingRepo] = useState(false);

	// Disconnect confirmation state
	const [showDisconnectConfirm, setShowDisconnectConfirm] = useState(false);

	// Load current GitHub configuration
	const {
		data: configData,
		isLoading: configLoading,
		isError: configError,
		isFetching: configFetching,
		refetch: refetchConfig,
	} = useGitHubConfig();

	useEffect(() => {
		if (
			!connectionStatus ||
			connectionStatus === "pending" ||
			connectionStatus === "running"
		)
			return;
		let active = true;
		void refetchConfig().then(() => {
			if (active) {
				setConnectionJob(null);
				setConnectionPreview(null);
				void refreshConnections();
			}
		});
		return () => {
			active = false;
		};
	}, [connectionStatus, refetchConfig, refreshConnections]);

	// Load repositories when token is saved but not configured
	const shouldLoadRepos = configData?.token_saved && !configData?.configured;
	const {
		data: reposData,
		isError: reposError,
		isFetching: reposFetching,
		refetch: refetchRepos,
	} = useGitHubRepositories(shouldLoadRepos ?? false);

	// Mutations
	const createRepoMutation = useCreateGitHubRepository();
	const disconnectMutation = useDisconnectGitHub();
	const previewItems = connectionPreview?.items ?? [];
	const conflicts = previewItems.filter(
		(item) => item.classification === "conflict",
	);
	const summaryCounts = {
		local: previewItems.filter(
			(item) => item.classification === "local_only",
		).length,
		remote: previewItems.filter(
			(item) => item.classification === "remote_only",
		).length,
		same: previewItems.filter((item) => item.classification === "identical")
			.length,
		conflict: conflicts.length,
	};

	// Mirror server-loaded configData into local state so handlers can patch
	// it without going back through the query cache. Adjust during render
	// with a previous-value sentinel to avoid setState-in-effect.
	const [prevConfigDataRef, setPrevConfigDataRef] = useState<
		GitHubConfigResponse | undefined
	>(undefined);
	if (configData && prevConfigDataRef !== configData) {
		setPrevConfigDataRef(configData);
		setConfig(configData);
		if (configData.token_saved && !configData.configured) {
			setTokenValid(true);
			if (usePersonalToken === null) setUsePersonalToken(true);
		}
	}

	// Load repositories when they become available for an unconfigured token.
	const [prevReposDataRef, setPrevReposDataRef] = useState<
		typeof reposData | undefined
	>(undefined);
	if (
		reposData?.repositories &&
		config?.token_saved &&
		!config?.configured &&
		prevReposDataRef !== reposData
	) {
		setPrevReposDataRef(reposData);
		setRepositories(reposData.repositories);
	}

	// Validate token and load repositories
	const handleTokenValidation = async () => {
		if (testingToken || saving) return;
		if (!token.trim()) {
			toast.error("Please enter a GitHub Personal Access Token");
			return;
		}

		setTestingToken(true);
		setTokenValid(null);
		setTokenError(null);
		setRepositories([]);
		setBranches([]);

		try {
			const response = await validateGitHubToken(token);
			setRepositories(response.repositories);
			setTokenValid(true);

			// Auto-select detected repo if available
			if (response.detected_repo) {
				await handleRepoSelection(
					response.detected_repo.full_name,
					response.detected_repo.branch,
				);

				toast.success("Token validated successfully", {
					description: `Detected existing repository: ${response.detected_repo.full_name}`,
				});
			} else {
				toast.success("Token validated successfully", {
					description: `Found ${response.repositories.length} accessible repositories`,
				});
			}
		} catch (error) {
			const message = getErrorMessage(error, "Failed to validate token");
			setTokenValid(false);
			setTokenError(message);
			toast.error("Token Validation Failed", { description: message });
		} finally {
			setTestingToken(false);
		}
	};

	// Load branches when repository is selected
	const handleRepoSelection = async (
		repoFullName: string,
		preferredBranch?: string,
		setupId: string | null = appSetupId,
	) => {
		const request = ++branchRequest.current;
		setBranchError(false);
		setSelectedRepo(repoFullName);
		setBranches([]);
		setSelectedBranch(preferredBranch || "main");
		setConnectionPreview(null);
		setConnectionJob(null);

		if (!repoFullName) {
			setLoadingBranches(false);
			return;
		}

		setLoadingBranches(true);
		try {
			const branchList = await listGitHubBranches(
				repoFullName,
				setupId ?? undefined,
			);
			if (request !== branchRequest.current) return;
			setBranches(branchList);

			// Auto-select main/master if available
			const defaultBranch =
				branchList.find((b) => b.name === preferredBranch) ||
				branchList.find((b) => b.name === "main") ||
				branchList.find((b) => b.name === "master") ||
				branchList[0];
			if (defaultBranch) {
				setSelectedBranch(defaultBranch.name);
			}
		} catch {
			if (request !== branchRequest.current) return;
			setBranchError(true);
		} finally {
			if (request === branchRequest.current) setLoadingBranches(false);
		}
	};

	// Create new repository
	const handleCreateRepository = async () => {
		if (creatingRepo) return;
		if (!newRepoName.trim()) {
			toast.error("Please enter a repository name");
			return;
		}

		setCreatingRepo(true);
		try {
			const newRepo = await createRepoMutation.mutateAsync({
				body: {
					name: newRepoName,
					description: newRepoDescription || null,
					private: newRepoPrivate,
					organization: null,
				},
			});

			toast.success("Repository created", {
				description: `Created ${newRepo.full_name}`,
			});

			// Update repositories list - refetch will happen automatically from mutation
			// For now, we manually update the state for immediate feedback
			setRepositories([
				...repositories,
				newRepo as unknown as GitHubRepoInfo,
			]);
			setSelectedRepo(newRepo.full_name);

			// Load branches for new repo
			await handleRepoSelection(newRepo.full_name);

			// Close dialog and reset form
			setShowCreateRepo(false);
			setNewRepoName("");
			setNewRepoDescription("");
			setNewRepoPrivate(true);
		} catch {
			// The dialog retains the draft and displays the mutation failure inline.
		} finally {
			setCreatingRepo(false);
		}
	};

	// Compare before any first connection can modify the workspace.
	const handleConfigure = async () => {
		if (saving || testingToken || loadingBranches || branchError) return;
		if (!config?.token_saved && tokenValid !== true && !appSetupId) {
			toast.error("Please validate your token first");
			return;
		}

		if (!selectedRepo) {
			toast.error("Please select a repository");
			return;
		}

		setSaving(true);
		setConnectionJob(null);
		try {
			const preview = await previewGitHubConnect({
				repository_url: selectedRepo,
				branch: selectedBranch,
				...(appSetupId ? { app_setup_id: appSetupId } : {}),
			});
			setConnectionPreview(preview);
			setConnectionStrategy("");
			setConflictDecisions({});
			setConfirmDestructive(false);
		} catch (error) {
			toast.error("Failed to review workspace connection", {
				description:
					error instanceof Error ? error.message : "Unknown error",
			});
		} finally {
			setSaving(false);
		}
	};

	const handleConnect = async () => {
		if (!connectionPreview || !connectionStrategy || saving) return;
		if (
			connectionStrategy === "reconcile" &&
			conflicts.some((item) => !conflictDecisions[item.path])
		) {
			toast.error("Choose local or remote for every conflict", {
				description:
					"Reconcile requires one decision for each conflicting path.",
			});
			return;
		}
		const discardsLocal = previewItems.some(
			(item) =>
				item.classification === "local_only" ||
				item.classification === "conflict",
		);
		if (
			connectionStrategy === "start_from_remote" &&
			discardsLocal &&
			!confirmDestructive
		) {
			toast.error("Confirm replacing local workspace content", {
				description:
					"Starting from the remote would discard reviewed local files.",
			});
			return;
		}
		setSaving(true);
		try {
			const operation = await enqueueGitHubConnect({
				preview_token: connectionPreview.token,
				...(appSetupId ? { app_setup_id: appSetupId } : {}),
				strategy: connectionStrategy,
				decisions:
					connectionStrategy === "reconcile" ? conflictDecisions : {},
				confirm_destructive:
					connectionStrategy === "start_from_remote" &&
					confirmDestructive,
			});
			setConnectionJob(operation);
			toast.success("GitHub connection queued", {
				description: operation.notification_id
					? "Progress will appear in notifications."
					: `Track durable job ${operation.job_id}.`,
			});
		} catch (error) {
			toast.error("Failed to queue GitHub connection", {
				description:
					error instanceof Error ? error.message : "Unknown error",
			});
		} finally {
			setSaving(false);
		}
	};

	// Disconnect GitHub integration
	const handleDisconnect = async () => {
		if (saving) return;
		setSaving(true);

		try {
			await disconnectMutation.mutateAsync({});
			setDisconnected(true);
			setConnectionId(null);
			setAppKey("");
			void connections.refetch();
			setShowDisconnectConfirm(false);
			setAppSetupId(null);
			setUsePersonalToken(false);

			// Reset all state
			setConfig({
				configured: false,
				token_saved: false,
				repo_url: null,
				branch: null,
				backup_path: null,
			});
			setToken("");
			setTokenValid(null);
			setRepositories([]);
			setBranches([]);
			setSelectedRepo("");
			setSelectedBranch("main");

			toast.success("Workspace Sync disconnected");
		} catch (error) {
			toast.error("Failed to disconnect GitHub", {
				description:
					error instanceof Error ? error.message : "Unknown error",
			});
		} finally {
			setSaving(false);
		}
	};

	if (configLoading) {
		return (
			<div
				role="status"
				aria-label="Loading GitHub configuration"
				className="flex items-center justify-center py-12"
			>
				<Loader2 className="h-8 w-8 animate-spin motion-reduce:animate-none text-muted-foreground" />
			</div>
		);
	}

	const readError = configError ? (
		<SettingsReadError
			resource="GitHub configuration"
			cached={false}
			pending={configFetching}
			onRetry={() => {
				void refetchConfig();
			}}
		/>
	) : null;
	if (!configData && !configError) return readError;

	const bound = inventory?.connections.find((c) => c.workspace_bound);
	const liveBound = bound && inventory?.access?.[bound.id];
	const boundRepo = bound?.repositories.find(
		(r) =>
			r.full_name.toLowerCase() ===
			(
				bound.workspace_repository ??
				config?.repo_url?.replace(/^https:\/\/github\.com\//i, "")
			)?.toLowerCase(),
	);
	const connectedWithApp = !!config?.configured && config.auth_kind === "app";
	const usingToken = usePersonalToken === true && !appSetupId;
	const showRepositoryFields =
		!!appSetupId || (usingToken && (tokenValid || config?.token_saved));

	const blockTokenRepos = usingToken && (reposFetching || reposError);
	const showPicker = !usingToken && !appSetupId;
	const branchOptions = branches.map((branch) => ({
		value: branch.name,
		detail: branch.protected ? "Protected" : undefined,
	}));
	if (
		!branchOptions.length &&
		selectedRepo &&
		!branchError &&
		!loadingBranches
	) {
		branchOptions.push({ value: selectedBranch, detail: "New Branch" });
	}

	const appSetup = (
		<GitHubAppSetup
			onLoadingChange={setWorkspaceLoading}
			onPurposeDetected={resumeAppSetup}
			onCallbackSettled={() => setCallbackPending(false)}
			homeScope={user?.organizationId ?? null}
			onConnectionSaved={() => {
				setResumedAppSetup(undefined);
				void refreshConnections();
				toast.success("GitHub account connected.");
			}}
			hideRegistration
			inventoryPending={!inventory && !callbackPending}
			connections={inventory?.connections}
			initialSetup={
				resumedAppSetup?.purpose === "workspace"
					? resumedAppSetup
					: undefined
			}
			hidden={addingConnection}
			onSetupRemoved={() => setResumedAppSetup(undefined)}
		/>
	);
	const busy = !!(
		checking ||
		configFetching ||
		reposFetching ||
		workspaceLoading ||
		accountsLoading
	);
	const content = (
		<div className="space-y-5" hidden={busy}>
			{readError}
			<header className="space-y-1">
				<h2 className="flex items-center gap-2 text-xl font-semibold">
					<Github className="size-5" aria-hidden="true" />
					GitHub
				</h2>
				<p className="text-sm text-muted-foreground">
					Manage connected accounts and repository access.
				</p>
			</header>
			<GitHubConnections
				key={resumedAppSetup?.setup_id ?? "initial"}
				onLoadingChange={setAccountsLoading}
				callbackPending={callbackPending}
				connectedSourceId={
					resumedAppSetup?.stage === "connected"
						? resumedAppSetup.source_id
						: undefined
				}
				callbackSetup={
					resumedAppSetup?.purpose === "solution" &&
					resumedAppSetup.stage !== "connected"
						? resumedAppSetup
						: undefined
				}
				requestedScope={searchParams.get("scope")}
				initialAuth={
					searchParams.get("setup") === "solution" &&
					searchParams.get("auth") === "token"
						? "token"
						: "app"
				}
				open={addingConnection}
				setOpen={setAddingConnection}
				tokenRepo={
					!configError &&
					!configFetching &&
					config?.configured &&
					!connectedWithApp
						? config.repo_url
						: null
				}
				onClose={() => {
					if (resumedAppSetup?.purpose === "solution")
						setResumedAppSetup(undefined);
				}}
			>
				{appSetup}
			</GitHubConnections>
			<Card
				hidden={
					addingConnection ||
					checking ||
					configFetching ||
					configError
				}
			>
				<CardHeader>
					<div className="flex items-center gap-2">
						<GitPullRequest
							className="size-4 text-primary"
							aria-hidden="true"
						/>
						<h3
							ref={headingRef}
							tabIndex={-1}
							className="text-base font-semibold focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
						>
							Workspace Sync
						</h3>
						<GitHubHelp label="About Workspace Sync">
							Use Source Control in the Code Editor to commit,
							push, and pull workspace files. You can review the
							files on both sides before connecting.
						</GitHubHelp>
					</div>
					<CardDescription>
						{config?.configured
							? "This repository and branch are configured for the workspace."
							: usingToken
								? "Validating a personal access token saves it for this workspace."
								: !writable.length
									? "Sync is off. Workspace Sync requires a connection with write access in this organization."
									: "Choose a repository and branch to review before syncing."}
					</CardDescription>
				</CardHeader>
				<CardContent className="space-y-5">
					{config?.configured && (
						<GitHubConnectionSummary
							accessProblem={
								connectedWithApp &&
								(liveBound?.status !== "verified" ||
									liveBound.contents !== "write" ||
									!boundRepo)
							}
							config={config}
							pending={saving}
							onDisconnect={() => {
								disconnectMutation.reset();
								setDisconnected(false);
								setShowDisconnectConfirm(true);
							}}
						/>
					)}
					{!config?.configured && !connectionJob && (
						<div className="space-y-2">
							<Label htmlFor="workspace-connection">
								<GitPullRequest
									className="size-4 text-info"
									aria-hidden="true"
								/>
								Connection
							</Label>
							<GitHubResourceSelect
								id="workspace-connection"
								placeholder="Select a Connection"
								value={
									usingToken
										? "pat"
										: apps.has(appKey)
											? appKey
											: ""
								}
								disabled={saving || preparing || testingToken}
								options={[
									...Array.from(apps, ([value, label]) => ({
										value,
										label,
									})),
									{
										value: "pat",
										label: "Personal Access Token",
										detail: "Workspace Only",
									},
								]}
								onChange={(v) => {
									setAppKey(v === "pat" ? "" : v);
									setUsePersonalToken(v === "pat");
									setToken("");
									setTokenError(null);
									const matches = writable.filter(
										(c) => String(c.app_id ?? c.id) === v,
									);
									setConnectionId(
										matches.length === 1
											? matches[0].id
											: null,
									);

									setAppSetupId(null);
									void handleRepoSelection("");
								}}
							/>
							{accounts.length > 1 && (
								<>
									<Label htmlFor="workspace-account">
										GitHub Account
									</Label>
									<GitHubResourceSelect
										id="workspace-account"
										placeholder="Select an Account"
										value={chosen?.id ?? ""}
										disabled={saving || preparing}
										options={accounts.map((c) => ({
											value: c.id,
											label:
												c.installation_account ??
												c.name ??
												c.app_name,
										}))}
										onChange={(id) => {
											setConnectionId(id);
											setAppSetupId(null);
											void handleRepoSelection("");
										}}
									/>
								</>
							)}
						</div>
					)}
					{!config?.configured &&
						!connectionJob &&
						(chosen || showPicker) && (
							<div className="space-y-2">
								<Label htmlFor="workspace-repo">
									<FolderGit2
										className="size-4 text-primary"
										aria-hidden="true"
									/>
									Repository
								</Label>
								<GitHubResourceSelect
									id="workspace-repo"
									placeholder={
										chosen && !chosen.repositories.length
											? "No Repositories Available"
											: "Select a Repository"
									}
									value={selectedRepo}
									disabled={
										saving ||
										preparing ||
										!chosen?.repositories.length
									}
									options={(chosen?.repositories ?? []).map(
										(r) => ({
											value: r.full_name,
										}),
									)}
									onChange={async (value) => {
										if (!chosen) return;
										const repo = chosen.repositories.find(
											(r) => r.full_name === value,
										);
										if (!repo) return;
										setConnectionId(chosen.id);
										setPreparing(true);
										setAppSetupId(null);
										void handleRepoSelection("");
										try {
											const setup =
												await prepareWorkspaceConnection(
													chosen.id,
													value,
												);
											setAppSetupId(setup.setup_id);
											await handleRepoSelection(
												value,
												repo.default_branch,
												setup.setup_id,
											);
										} catch (error) {
											toast.error(
												getErrorMessage(
													error,
													"Could not verify workspace access.",
												),
											);
										} finally {
											setPreparing(false);
										}
									}}
								/>
							</div>
						)}
					{chosen &&
						!chosen.repositories.length &&
						!connectionJob && (
							<p className="text-sm text-muted-foreground">
								Manage repository access on GitHub for{" "}
								{chosen.installation_account ?? chosen.name}.
							</p>
						)}

					{connectionJob && !config?.configured && (
						<p
							role="status"
							className="text-sm text-muted-foreground"
						>
							Connection queued. Follow its progress in
							notifications.
						</p>
					)}
					{!config?.configured && !connectionJob && (
						<>
							{usingToken && (
								<GitHubTokenField
									value={token}
									saved={!!config?.token_saved}
									valid={tokenValid}
									error={tokenError}
									pending={testingToken}
									disabled={saving}
									onChange={(value) => {
										setToken(value);
										setTokenValid(null);
										setTokenError(null);
									}}
									onValidate={() => {
										void handleTokenValidation();
									}}
								/>
							)}

							{/* GitHub App setup owns its repository field. */}
							{showRepositoryFields && !appSetupId && !chosen && (
								<div className="space-y-2">
									<div className="flex items-center justify-between gap-3">
										<Label htmlFor="repository">
											<FolderGit2
												className="size-4 text-primary"
												aria-hidden="true"
											/>
											Repository
										</Label>
										{!appSetupId &&
											config?.auth_kind !== "app" && (
												<Button
													variant="ghost"
													size="sm"
													className="min-h-11"
													disabled={saving}
													onClick={() => {
														createRepoMutation.reset();
														setShowCreateRepo(true);
													}}
												>
													<Plus className="h-4 w-4 mr-1" />
													Create New
												</Button>
											)}
									</div>
									<GitHubResourceSelect
										id="repository"
										value={
											blockTokenRepos ? "" : selectedRepo
										}
										onChange={(value) => {
											void handleRepoSelection(value);
										}}
										placeholder={
											reposFetching
												? "Loading repositories…"
												: reposError
													? "Repositories Unavailable"
													: "Select a repository"
										}
										disabled={saving || blockTokenRepos}
										options={
											blockTokenRepos
												? []
												: repositories.map((repo) => ({
														value: repo.full_name,
														detail: repo.private
															? "Private"
															: undefined,
													}))
										}
									/>
									{usingToken && reposError && (
										<SettingsReadError
											resource="GitHub repositories"
											cached={false}
											pending={reposFetching}
											onRetry={() => {
												void refetchRepos();
											}}
										/>
									)}
									{usingToken &&
										!reposError &&
										!reposFetching &&
										repositories.length === 0 && (
											<p className="text-sm text-muted-foreground">
												No repositories available.
												Create one or check the saved
												token’s repository access.
											</p>
										)}
								</div>
							)}

							{!blockTokenRepos &&
								(showRepositoryFields || showPicker) && (
									<div className="space-y-2">
										<Label htmlFor="branch">
											<GitBranch
												className="size-4 text-primary"
												aria-hidden="true"
											/>
											Branch
										</Label>
										<GitHubResourceSelect
											id="branch"
											value={
												selectedRepo
													? selectedBranch
													: ""
											}
											onChange={(branch) => {
												setSelectedBranch(branch);
												setConnectionPreview(null);
												setConnectionJob(null);
											}}
											placeholder={
												loadingBranches
													? "Loading Branches…"
													: "Select a Branch"
											}
											loading={loadingBranches}
											disabled={
												!selectedRepo ||
												branchError ||
												saving
											}
											options={branchOptions}
										/>
										{branchError && (
											<SettingsReadError
												resource="repository branches"
												cached={false}
												pending={loadingBranches}
												onRetry={() => {
													void handleRepoSelection(
														selectedRepo,
														selectedBranch,
													);
												}}
											/>
										)}
										{!selectedRepo && (
											<p className="text-xs text-muted-foreground">
												Select a repository first
											</p>
										)}
									</div>
								)}

							{!blockTokenRepos && connectionPreview && (
								<section
									aria-label="Review workspace connection"
									className="space-y-4 rounded-[var(--bf-radius-control)] border border-border/70 bg-muted/20 p-4"
								>
									<div className="space-y-1">
										<h3 className="flex items-center gap-2 font-medium">
											<ClipboardCheck
												className="size-4 text-primary"
												aria-hidden="true"
											/>
											Review workspace connection
										</h3>
										<p className="text-sm text-muted-foreground">
											The comparison is bound to this
											repository and branch. If either
											changes, review it again.
										</p>
									</div>
									<div
										aria-label="Connection summary"
										className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4"
									>
										<span>
											<strong>
												{summaryCounts.local}
											</strong>{" "}
											local-only
										</span>
										<span>
											<strong>
												{summaryCounts.remote}
											</strong>{" "}
											remote-only
										</span>
										<span>
											<strong>
												{summaryCounts.same}
											</strong>{" "}
											same
										</span>
										<span>
											<strong>
												{summaryCounts.conflict}
											</strong>{" "}
											conflict
											{summaryCounts.conflict === 1
												? ""
												: "s"}
										</span>
									</div>

									<RadioGroup
										value={connectionStrategy}
										onValueChange={(value) =>
											setConnectionStrategy(
												value as GitConnectRequest["strategy"],
											)
										}
										aria-label="Connection strategy"
									>
										<label
											htmlFor="publish-local"
											className={strategyChoice}
										>
											<RadioGroupItem
												className="shrink-0"
												value="publish_local"
												id="publish-local"
											/>
											<span className="space-y-1">
												<span>
													Publish local workspace
												</span>
												<span className="block text-xs font-normal text-muted-foreground">
													Creates the remote branch
													from local files. This is
													unavailable when the remote
													branch already has content.
												</span>
											</span>
										</label>
										<label
											htmlFor="start-from-remote"
											className={strategyChoice}
										>
											<RadioGroupItem
												className="shrink-0"
												value="start_from_remote"
												id="start-from-remote"
											/>
											<span className="space-y-1">
												<span>Start from remote</span>
												<span className="block text-xs font-normal text-muted-foreground">
													Replaces reviewed local-only
													files with the remote
													branch.
												</span>
											</span>
										</label>
										<label
											htmlFor="reconcile"
											className={strategyChoice}
										>
											<RadioGroupItem
												className="shrink-0"
												value="reconcile"
												id="reconcile"
											/>
											<span className="space-y-1">
												<span>Reconcile both</span>
												<span className="block text-xs font-normal text-muted-foreground">
													Keeps both sides where
													possible and asks you to
													choose every conflict.
												</span>
											</span>
										</label>
									</RadioGroup>

									{connectionStrategy ===
										"start_from_remote" &&
										previewItems.some(
											(item) =>
												item.classification ===
													"local_only" ||
												item.classification ===
													"conflict",
										) && (
											<div className="flex items-start gap-3 rounded-[var(--bf-radius-control)] border border-destructive/40 bg-destructive/5 p-3">
												<Checkbox
													id="confirm-destructive-connect"
													checked={confirmDestructive}
													onCheckedChange={(
														checked,
													) =>
														setConfirmDestructive(
															checked === true,
														)
													}
												/>
												<Label
													htmlFor="confirm-destructive-connect"
													className="font-normal"
												>
													I understand this replaces
													the reviewed local-only and
													conflicting files with the
													remote branch.
												</Label>
											</div>
										)}

									{connectionStrategy === "reconcile" &&
										conflicts.length > 0 && (
											<div className="space-y-2">
												<Label>Resolve conflicts</Label>
												<div className="max-h-56 space-y-2 overflow-y-auto pr-1">
													{conflicts.map((item) => (
														<div
															key={item.path}
															className="rounded-[var(--bf-radius-control)] border border-border/70 p-3"
														>
															<p className="mb-2 break-all font-mono text-xs">
																{item.path}
															</p>
															<RadioGroup
																value={
																	conflictDecisions[
																		item
																			.path
																	] ?? ""
																}
																onValueChange={(
																	value,
																) =>
																	setConflictDecisions(
																		(
																			current,
																		) => ({
																			...current,
																			[item.path]:
																				value as
																					| "local"
																					| "remote",
																		}),
																	)
																}
																aria-label={`Decision for ${item.path}`}
																className="grid grid-cols-1 gap-2 sm:grid-cols-2"
															>
																<label
																	htmlFor={`local-${item.path}`}
																	className={
																		conflictChoice
																	}
																>
																	<RadioGroupItem
																		className="shrink-0"
																		value="local"
																		id={`local-${item.path}`}
																	/>
																	<span className="min-w-0 font-normal [overflow-wrap:anywhere]">
																		Keep
																		local:{" "}
																		{
																			item.path
																		}
																	</span>
																</label>
																<label
																	htmlFor={`remote-${item.path}`}
																	className={
																		conflictChoice
																	}
																>
																	<RadioGroupItem
																		className="shrink-0"
																		value="remote"
																		id={`remote-${item.path}`}
																	/>
																	<span className="min-w-0 font-normal [overflow-wrap:anywhere]">
																		Keep
																		remote:{" "}
																		{
																			item.path
																		}
																	</span>
																</label>
															</RadioGroup>
														</div>
													))}
												</div>
											</div>
										)}

									<Button
										onClick={() => {
											void handleConnect();
										}}
										className="min-h-11 w-full sm:w-auto"
										disabled={
											saving ||
											!connectionStrategy ||
											(connectionStrategy ===
												"reconcile" &&
												conflicts.some(
													(item) =>
														!conflictDecisions[
															item.path
														],
												)) ||
											(connectionStrategy ===
												"start_from_remote" &&
												previewItems.some(
													(item) =>
														item.classification ===
															"local_only" ||
														item.classification ===
															"conflict",
												) &&
												!confirmDestructive)
										}
									>
										{saving ? (
											<>
												<Loader2 className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none" />
												Connecting...
											</>
										) : (
											<>
												{" "}
												<Github className="mr-2 h-4 w-4" />
												Connect GitHub
											</>
										)}
									</Button>
								</section>
							)}

							{!blockTokenRepos &&
								showRepositoryFields &&
								!connectionPreview && (
									<div className="flex justify-end">
										<Button
											onClick={handleConfigure}
											className="min-h-11 w-full sm:w-auto"
											disabled={
												saving ||
												testingToken ||
												loadingBranches ||
												branchError ||
												!selectedRepo ||
												(!appSetupId &&
													!config?.token_saved &&
													tokenValid !== true)
											}
										>
											{saving ? (
												<>
													<Loader2 className="h-4 w-4 mr-2 animate-spin motion-reduce:animate-none" />
													Reviewing...
												</>
											) : (
												<>
													<Github className="h-4 w-4 mr-2" />
													Review connection
												</>
											)}
										</Button>
									</div>
								)}
						</>
					)}
				</CardContent>
			</Card>

			<GitHubCreateRepositoryDialog
				open={showCreateRepo}
				name={newRepoName}
				description={newRepoDescription}
				isPrivate={newRepoPrivate}
				pending={creatingRepo}
				failed={createRepoMutation.isError}
				onClose={() => setShowCreateRepo(false)}
				onConfirm={() => {
					void handleCreateRepository();
				}}
				onNameChange={setNewRepoName}
				onDescriptionChange={setNewRepoDescription}
				onPrivateChange={setNewRepoPrivate}
			/>

			<GitHubDisconnectDialog
				open={showDisconnectConfirm}
				pending={saving}
				failed={disconnectMutation.isError}
				completed={disconnected}
				returnFocusRef={headingRef}
				onClose={() => setShowDisconnectConfirm(false)}
				onConfirm={() => {
					void handleDisconnect();
				}}
			/>
		</div>
	);
	return (
		<>
			{busy && (
				<div
					role="status"
					className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground"
				>
					<Loader2 className="size-4 animate-spin motion-reduce:animate-none" />
					Checking GitHub access…
				</div>
			)}
			{content}
		</>
	);
}
