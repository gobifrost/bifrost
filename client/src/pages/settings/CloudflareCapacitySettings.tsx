import { useCallback, useEffect, useRef, useState } from "react";
import { ExternalLink, Loader2, RefreshCw } from "lucide-react";
import { toast } from "sonner";

import { CloudflareIcon } from "@/components/icons/CloudflareIcon";
import { Button } from "@/components/ui/button";
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
	CardTitle,
} from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import { CloudflareCostEstimate } from "./CloudflareCostEstimate";
import { SettingsLoadError } from "@/components/shared/SettingsLoadError";
import { observePlatformJob } from "@/services/platformJobs";
import { webSocketService, type PlatformJobUpdate } from "@/services/websocket";
import {
	authorizeCloudflareOAuth,
	connectCloudflareCapacity,
	getCloudflareCapacity,
	updateCloudflareCapacityRules,
	type CloudflareCapacityConnectRequest,
	type CloudflareCapacityRules,
	type CloudflareCapacityStatus,
	type CloudflareOAuthClientRequest,
} from "@/services/workerCapacity";

const TERMINAL_JOB_STATUSES = new Set([
	"succeeded",
	"failed",
	"cancelled",
	"requires_action",
]);

const DEFAULT_RULES: CloudflareCapacityRules = {
	workflows: true,
	agents: true,
	app_builds: true,
	other_jobs: true,
	prefer_kubernetes: false,
	workflow_placement: "automatic",
	agent_placement: "automatic",
	app_build_placement: "automatic",
	other_job_placement: "automatic",
};

function maxWorkersValue(value: string): number | null {
	const parsed = Number(value);
	return Number.isInteger(parsed) && parsed >= 1 && parsed <= 50
		? parsed
		: null;
}

function statusPresentation(status: CloudflareCapacityStatus["status"]) {
	switch (status) {
		case "ready":
			return { label: "Provider Ready", variant: "success" as const };
		case "provisioning":
			return { label: "Setup In Progress", variant: "info" as const };
		case "account_selection_required":
			return {
				label: "Account Selection Required",
				variant: "warning" as const,
			};
		case "failed":
			return { label: "Setup Needs Attention", variant: "destructive" as const };
		default:
			return { label: "Not Connected", variant: "outline" as const };
	}
}

function formatBytes(bytes: number | null | undefined) {
	if (bytes === 4 * 1024 ** 3) return "4 GiB";
	if (bytes == null) return null;
	return `${Math.round(bytes / 1024 ** 3)} GiB`;
}

function isTerminalJob(job: PlatformJobUpdate) {
	return TERMINAL_JOB_STATUSES.has(job.status);
}

export function useCloudflareCapacitySettings() {
	const mounted = useRef(true);
	const setupRevision = useRef(0);
	const handledOAuthCallback = useRef(false);
	const [capacity, setCapacity] = useState<CloudflareCapacityStatus | null>(null);
	const [loading, setLoading] = useState(true);
	const [loadError, setLoadError] = useState<string | null>(null);
	const [apiKey, setApiKey] = useState("");
	const [maxWorkers, setMaxWorkers] = useState("2");
	const [accountId, setAccountId] = useState("");
	const [submitting, setSubmitting] = useState(() => {
		const query = new URLSearchParams(window.location.search);
		return Boolean(query.get("code") && query.get("state") && !query.has("error"));
	});
	const [submitError, setSubmitError] = useState<string | null>(() => {
		const query = new URLSearchParams(window.location.search);
		const error = query.get("error");
		if (!query.has("state") || !error) return null;
		return error === "access_denied"
			? "Cloudflare sign-in was not completed. Sign in again and approve access to continue."
			: "Cloudflare could not complete sign-in. Check the OAuth client settings and try again.";
	});
	const [jobId, setJobId] = useState<string | null>(null);
	const [progress, setProgress] = useState<string | null>(null);
	const [rules, setRules] = useState<CloudflareCapacityRules>(DEFAULT_RULES);
	const [savingRules, setSavingRules] = useState(false);
	const [rulesError, setRulesError] = useState<string | null>(null);

	const applyCapacity = useCallback((status: CloudflareCapacityStatus) => {
		setCapacity(status);
		if (status.max_workers != null) {
			setMaxWorkers(String(status.max_workers));
		}
		setAccountId(status.account_id ?? "");
		setRules(status.rules ?? DEFAULT_RULES);
		if (status.status === "provisioning" && status.last_job_id) {
			setJobId(status.last_job_id);
		}
	}, []);

	const fetchCapacity = useCallback(async () => {
		const revision = setupRevision.current;
		const status = await getCloudflareCapacity();
		// A read started before an accepted setup can describe the old connection.
		if (!mounted.current || setupRevision.current !== revision) return;
		applyCapacity(status);
	}, [applyCapacity]);

	const loadCapacity = useCallback(async () => {
		setLoading(true);
		setLoadError(null);
		try {
			await fetchCapacity();
		} catch (error) {
			if (mounted.current) {
				setLoadError(
					error instanceof Error
						? error.message
						: "Could not load Cloudflare capacity.",
				);
			}
		} finally {
			if (mounted.current) setLoading(false);
		}
	}, [fetchCapacity]);

	useEffect(() => {
		mounted.current = true;
		const initialLoad = async () => {
			try {
				await fetchCapacity();
			} catch (error) {
				if (mounted.current) {
					setLoadError(
						error instanceof Error
							? error.message
							: "Could not load Cloudflare capacity.",
					);
				}
			} finally {
				if (mounted.current) setLoading(false);
			}
		};
		void initialLoad();
		return () => {
			mounted.current = false;
		};
	}, [fetchCapacity]);

	useEffect(() => {
		if (!jobId) return;
		let terminalHandled = false;
		const handleUpdate = (job: PlatformJobUpdate) => {
			if (!mounted.current) return;
			if (job.progress.phase) setProgress(job.progress.phase);
			if (!isTerminalJob(job) || terminalHandled) return;
			terminalHandled = true;
			setJobId(null);
			setProgress(null);
			void loadCapacity();
		};
		// Subscribe first, then recover the narrow accepted-response-to-notification
		// race with one durable snapshot. Progress remains notification-driven.
		const unsubscribe = webSocketService.onPlatformJobUpdate(jobId, handleUpdate);
		const observation = observePlatformJob(jobId, handleUpdate);
		void observation.promise.catch(() => undefined);
		return () => {
			unsubscribe();
			observation.cancel();
		};
	}, [jobId, loadCapacity]);

	const selectedAccountRequired =
		capacity?.status === "account_selection_required" &&
		(capacity.accounts?.length ?? 0) > 1;
	const workerLimit = maxWorkersValue(maxWorkers);
	const initialConnection = capacity?.status === "unconfigured";
	const busy = loading || submitting || capacity?.status === "provisioning";
	const canConnect =
		!busy &&
		workerLimit !== null &&
		(!initialConnection || apiKey.trim().length > 0) &&
		(!selectedAccountRequired || accountId.length > 0);

	const startSetup = useCallback((
		request: CloudflareCapacityConnectRequest, action: "connect" | "replace",
	) => connectCloudflareCapacity(request).then(
		(accepted) => {
			if (!mounted.current) return;
			setupRevision.current += 1;
			setCapacity(accepted.connection);
			setRules(accepted.connection.rules ?? DEFAULT_RULES);
			setJobId(accepted.job_id);
			setProgress("Cloudflare setup has started");
			toast.success(
				action === "replace"
					? "Cloudflare API token replacement started"
					: "Cloudflare setup started",
				{ description: "Progress is available in Notifications." },
			);
		},
		(error: unknown) => {
			if (mounted.current) {
				setSubmitError(
					error instanceof Error
						? error.message
						: "Could not start Cloudflare setup.",
				);
			}
		},
	).finally(() => {
		// Credentials are write-only and never survive an attempted request.
		if (mounted.current) {
			setApiKey("");
			setSubmitting(false);
		}
	}), []);

	useEffect(() => {
		if (handledOAuthCallback.current) return;
		const url = new URL(window.location.href);
		const code = url.searchParams.get("code");
		const state = url.searchParams.get("state");
		const error = url.searchParams.get("error");
		if (!state || (!code && !error)) return;
		handledOAuthCallback.current = true;
		for (const key of ["code", "state", "error", "error_description"]) url.searchParams.delete(key);
		window.history.replaceState(window.history.state, "", url);
		if (!error && code) {
			void startSetup({ oauth_code: code, oauth_state: state }, "connect");
		}
	}, [startSetup]);

	const beginOAuth = async (credentials?: CloudflareOAuthClientRequest) => {
		if (workerLimit === null || busy) return;
		setSubmitting(true);
		setSubmitError(null);
		try {
			const url = await authorizeCloudflareOAuth(workerLimit, credentials);
			window.location.assign(url);
		} catch (error) {
			if (mounted.current) {
				setSubmitError(error instanceof Error ? error.message : "Could not start Cloudflare sign-in.");
				setSubmitting(false);
			}
		}
	};

	const submit = async (action: "connect" | "replace") => {
		if (!capacity || !canConnect || workerLimit === null) return;
		const request: CloudflareCapacityConnectRequest = { max_workers: workerLimit };
		if (initialConnection || action === "replace") {
			const token = apiKey.trim();
			if (!token) return;
			request.api_key = token;
		}
		if (selectedAccountRequired) request.account_id = accountId;
		setSubmitting(true);
		setSubmitError(null);
		await startSetup(request, action);
	};

	const saveRules = async () => {
		if (!capacity || savingRules) return;
		setSavingRules(true);
		setRulesError(null);
		try {
			const status = await updateCloudflareCapacityRules(rules);
			if (!mounted.current) return;
			setCapacity(status);
			setRules(status.rules ?? rules);
			toast.success("Job placement saved");
		} catch (error) {
			if (mounted.current) {
				setRulesError(
					error instanceof Error
						? error.message
						: "Could not save job placement.",
				);
			}
		} finally {
			if (mounted.current) setSavingRules(false);
		}
	};

	const presentation = capacity ? statusPresentation(capacity.status) : null;
	const memoryLimit = formatBytes(capacity?.memory_limit_bytes);
	const actionLabel =
		capacity?.status === "account_selection_required"
			? "Continue Setup"
			: capacity?.status === "failed"
				? "Retry Setup"
				: capacity?.status === "ready"
					? "Update Workers"
					: "Connect Cloudflare";
	const rulesDirty = capacity
		? (Object.keys(DEFAULT_RULES) as (keyof CloudflareCapacityRules)[]).some(
				(key) =>
					(rules[key] ?? DEFAULT_RULES[key]) !==
					(capacity.rules?.[key] ?? DEFAULT_RULES[key]),
			)
		: false;
	const rulesDisabled = !capacity || savingRules || submitting;

	return {
		capacity, loading, loadError, apiKey, setApiKey, maxWorkers, setMaxWorkers,
		accountId, setAccountId, submitting, submitError, progress, rules, setRules,
		savingRules, rulesError, loadCapacity, selectedAccountRequired, workerLimit,
		initialConnection, busy, canConnect, submit, beginOAuth, saveRules, presentation,
		memoryLimit, actionLabel, rulesDirty, rulesDisabled,
	};
}

type CloudflareSettingsState = ReturnType<typeof useCloudflareCapacitySettings>;

export function CloudflareCapacitySettings({ state }: { state: CloudflareSettingsState }) {
	const {
		capacity, loading, loadError, apiKey, setApiKey, maxWorkers, setMaxWorkers,
		accountId, setAccountId, submitting, submitError, progress, loadCapacity,
		selectedAccountRequired, workerLimit, initialConnection, busy, canConnect,
		submit, beginOAuth, presentation, memoryLimit, actionLabel,
	} = state;

	const [selectedMethod, setSelectedMethod] = useState("oauth");
	const [clientId, setClientId] = useState("");
	const [clientSecret, setClientSecret] = useState("");
	const hasClientDraft = Boolean(clientId.trim() || clientSecret);
	const needsOAuthClient = !capacity?.oauth_client_configured || hasClientDraft;
	const connectionMethod = capacity?.oauth_available ? selectedMethod : "token";
	const canChooseCredentials = initialConnection || capacity?.status === "ready" || capacity?.status === "failed";

	return (
		<Card>
			<CardHeader>
				<div className="flex flex-wrap items-center gap-2">
					<CloudflareIcon className="size-5" />
					<CardTitle>Cloudflare Workers</CardTitle>
					{presentation && <Badge variant={presentation.variant}>{presentation.label}</Badge>}
				</div>
				<CardDescription>
					Connect Cloudflare Containers and manage the worker limit.
				</CardDescription>
			</CardHeader>
			<CardContent className="space-y-5">
				{loading && (
					<p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
						<Loader2 aria-hidden="true" className="size-4 animate-spin motion-reduce:animate-none" />
						Loading Cloudflare capacity…
					</p>
				)}
				{loadError && (
					<SettingsLoadError
						name="Cloudflare capacity"
						onRetry={() => void loadCapacity()}
					/>
				)}
				{capacity && !loading && (
					<>
						{capacity.status === "ready" && (
							<p role="status" className="text-sm text-muted-foreground">
								Cloudflare verified the connection. See Capacity Overview for running workers.
							</p>
						)}
						{capacity.status === "provisioning" && (
							<p role="status" className="text-sm text-muted-foreground">
								{progress ?? "Cloudflare setup is in progress."} Progress is available
								in Notifications.
							</p>
						)}
						{capacity.status === "account_selection_required" && (
							<p role="status" className="text-sm text-muted-foreground">
								Choose the Cloudflare account for this installation to continue setup.
							</p>
						)}
						{capacity.error && (
							<p role="alert" className="text-sm text-destructive [overflow-wrap:anywhere]">
								{capacity.error}
							</p>
						)}
						{submitError && (
							<p role="alert" className="text-sm text-destructive [overflow-wrap:anywhere]">
								{submitError}
							</p>
						)}

						{canChooseCredentials && (
							<div className="space-y-4 border-t pt-5">
								{capacity.oauth_available && (
									<div className="space-y-2">
										<p id="cloudflare-connection-method" className="text-sm font-medium">Connection Method</p>
										<RadioGroup
											aria-labelledby="cloudflare-connection-method"
											className="flex flex-wrap gap-x-5"
											value={connectionMethod}
											disabled={busy}
											onValueChange={(method) => {
												setSelectedMethod(method);
												setApiKey("");
												setClientId("");
												setClientSecret("");
											}}
										>
											<Label className="min-h-11">
												<RadioGroupItem value="oauth" />
												OAuth
											</Label>
											<Label className="min-h-11">
												<RadioGroupItem value="token" />
												API Token
											</Label>
										</RadioGroup>
									</div>
								)}
								{!capacity.oauth_available && (
									<p className="text-sm text-muted-foreground">
										OAuth requires a public HTTPS URL and a Cloudflare connection managed in Settings.
									</p>
								)}
								{connectionMethod === "oauth" ? (
									<div className="space-y-2">
										<div className="space-y-3">
											<a
												className="inline-flex items-center gap-1.5 text-sm text-primary underline underline-offset-4"
												href="https://developers.cloudflare.com/fundamentals/oauth/create-an-oauth-client/"
												target="_blank"
												rel="noreferrer"
												aria-label="Setup Guide (opens in a new tab)"
											>
												Setup Guide <ExternalLink aria-hidden="true" className="size-3.5" />
											</a>
											<p className="text-sm text-muted-foreground">
												Register an OAuth client in Cloudflare with Authorization Code, refresh
												tokens and <code>client_secret_basic</code>. Allow <code>account-settings.read</code>,{" "}
												<code>workers-scripts.write</code> and <code>containers.write</code>.
											</p>
											{capacity.oauth_redirect_uri && (
												<div className="space-y-1">
													<Label htmlFor="cloudflare-oauth-callback">Callback URL</Label>
													<Input id="cloudflare-oauth-callback" readOnly value={capacity.oauth_redirect_uri} />
												</div>
											)}
											<div className="grid gap-3 sm:grid-cols-2">
												<div className="space-y-1">
													<Label htmlFor="cloudflare-client-id">Client ID</Label>
													<Input id="cloudflare-client-id" value={clientId} disabled={busy}
														onChange={(event) => setClientId(event.target.value)} />
												</div>
												<div className="space-y-1">
													<Label htmlFor="cloudflare-client-secret">Client Secret</Label>
													<Input id="cloudflare-client-secret" type="password" autoComplete="off"
														value={clientSecret} disabled={busy}
														onChange={(event) => setClientSecret(event.target.value)} />
												</div>
											</div>
											{capacity.oauth_client_configured && (
												<p className="text-sm text-muted-foreground">
													Enter both fields to replace the saved client. Leave them blank to reconnect with it.
												</p>
											)}
										</div>
										<Button
											type="button"
											className="min-h-11"
											disabled={busy || workerLimit === null || (needsOAuthClient && (!clientId.trim() || !clientSecret))}
											onClick={() => {
												const credentials = needsOAuthClient
													? { client_id: clientId.trim(), client_secret: clientSecret }
													: undefined;
												void beginOAuth(credentials).finally(() => setClientSecret(""));
											}}
										>
											Sign In With Cloudflare
										</Button>
									</div>
								) : (
									<div className="space-y-2">
										<Label htmlFor="cloudflare-api-token">
											{initialConnection ? "Cloudflare API Token" : "Replace Cloudflare API Token"}
										</Label>
										<Input
											id="cloudflare-api-token"
											type="password"
											autoComplete="off"
											className="min-h-11"
											value={apiKey}
											disabled={busy}
											onChange={(event) => setApiKey(event.target.value)}
										/>
										<p className="text-sm text-muted-foreground">
											Paste a scoped API token created in Cloudflare. Bifrost clears this field after each attempt.
										</p>
										<Button
											type="button"
											variant={initialConnection ? "default" : "outline"}
											className="min-h-11"
											disabled={!canConnect || !apiKey.trim()}
											onClick={() => void submit(initialConnection ? "connect" : "replace")}
										>
											{initialConnection ? "Connect Cloudflare" : "Replace API Token"}
										</Button>
									</div>
								)}
							</div>
						)}

						{capacity.status !== "provisioning" && (
							<div className="grid gap-5 sm:grid-cols-2">
								<div className="space-y-2">
									<Label htmlFor="cloudflare-max-workers">Max Cloudflare Workers</Label>
									<Input
										id="cloudflare-max-workers"
										type="number"
										inputMode="numeric"
										min={1}
										max={50}
										className="min-h-11 w-full sm:w-40"
										value={maxWorkers}
										disabled={busy}
										aria-invalid={workerLimit === null || undefined}
										onChange={(event) => setMaxWorkers(event.target.value)}
									/>
									<p className="text-sm text-muted-foreground">
										Choose 1–50 workers. The default is 2.
									</p>
								</div>
								{selectedAccountRequired && (
									<div className="space-y-2">
										<Label htmlFor="cloudflare-account">Cloudflare Account</Label>
										<Select value={accountId} onValueChange={setAccountId} disabled={busy}>
											<SelectTrigger id="cloudflare-account" className="min-h-11 w-full">
												<SelectValue placeholder="Select an account" />
											</SelectTrigger>
											<SelectContent>
												{capacity.accounts?.map((account) => (
													<SelectItem key={account.id} value={account.id} className="min-h-11">
														{account.name}
													</SelectItem>
												))}
											</SelectContent>
										</Select>
									</div>
								)}
							</div>
						)}

						{capacity.status === "ready" && (
							<dl className="grid gap-4 border-t pt-5 text-sm sm:grid-cols-2">
								<div><dt className="text-muted-foreground">Memory Limit</dt><dd className="mt-1 font-medium">{memoryLimit ?? "4 GiB"} per worker (fixed)</dd></div>
								<div><dt className="text-muted-foreground">Worker Version</dt><dd className="mt-1 font-medium [overflow-wrap:anywhere]">{capacity.worker_version ?? "Unavailable"}</dd></div>
							</dl>
						)}

						{capacity.status !== "provisioning" && (
							<div className="flex flex-wrap items-center gap-3 border-t pt-5">
								{!initialConnection && (
									<Button type="button" className="min-h-11" disabled={!canConnect} onClick={() => void submit("connect")}>
										{submitting && <Loader2 aria-hidden="true" className="mr-2 size-4 animate-spin motion-reduce:animate-none" />}
										{actionLabel}
									</Button>
								)}
								<Button type="button" variant="ghost" className="min-h-11" disabled={busy} onClick={() => void loadCapacity()}>
									<RefreshCw aria-hidden="true" className="mr-2 size-4" />
									Reload Status
								</Button>
							</div>
						)}
					</>
				)}
				{capacity && !loading && (
					<CloudflareCostEstimate
						maxWorkers={workerLimit}
						memoryLimitBytes={capacity.memory_limit_bytes}
					/>
				)}
			</CardContent>
		</Card>
	);
}

const PLACEMENT_FIELDS = [
	{ field: "workflow_placement", label: "Workflows and Services Placement" },
	{ field: "agent_placement", label: "Agents and Summaries Placement" },
	{ field: "app_build_placement", label: "Compatible App Builds Placement" },
	{ field: "other_job_placement", label: "Other Compatible Jobs Placement" },
] as const;

export function CloudflarePlacementSettings({ state }: { state: CloudflareSettingsState }) {
	const {
		rules, setRules, rulesError, rulesDisabled, rulesDirty, savingRules, saveRules,
	} = state;

	return (
		<Card>
			<CardHeader>
				<CardTitle>Provider by Job Type</CardTitle>
				<CardDescription>
					Automatic uses local capacity first and can scale to Cloudflare. A provider pin keeps Normal work queued for that provider. Fast Path stays local.
				</CardDescription>
			</CardHeader>
			<CardContent className="space-y-4">
				<div className="grid gap-4 sm:grid-cols-2">
					{PLACEMENT_FIELDS.map(({ field, label }) => (
						<div className="space-y-2" key={field}>
							<Label htmlFor={field}>{label}</Label>
							<Select
								value={rules[field] === "prefer_cloudflare" ? "automatic" : rules[field] ?? "automatic"}
								disabled={rulesDisabled}
								onValueChange={(value) => {
									if (value === "automatic" || value === "require_kubernetes" || value === "require_cloudflare") {
										setRules((previous) => ({ ...previous, [field]: value }));
									}
								}}
							>
								<SelectTrigger id={field} className="min-h-11 w-full">
									<SelectValue />
								</SelectTrigger>
								<SelectContent>
									<SelectItem value="automatic">Automatic</SelectItem>
									<SelectItem value="require_kubernetes">Kubernetes</SelectItem>
									<SelectItem value="require_cloudflare">Cloudflare</SelectItem>
								</SelectContent>
							</Select>
						</div>
					))}
				</div>
				{rulesError && <p role="alert" className="text-sm text-destructive [overflow-wrap:anywhere]">{rulesError}</p>}
				<Button type="button" variant="outline" className="min-h-11" disabled={rulesDisabled || !rulesDirty} onClick={() => void saveRules()}>
					{savingRules && <Loader2 aria-hidden="true" className="mr-2 size-4 animate-spin motion-reduce:animate-none" />}
					Save Job Placement
				</Button>
			</CardContent>
		</Card>
	);
}
