import { useCallback, useEffect, useRef, useState } from "react";
import { Cloud, Loader2, RefreshCw } from "lucide-react";
import { toast } from "sonner";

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
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import { CloudflareCostEstimate } from "./CloudflareCostEstimate";
import { SettingsLoadError } from "@/components/shared/SettingsLoadError";
import { SettingsToggleRow } from "@/components/shared/SettingsToggleRow";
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
		return query.has("state") && query.has("error") ? "Cloudflare sign-in was not completed." : null;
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
		const status = await getCloudflareCapacity();
		if (!mounted.current) return;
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
			setCapacity(accepted.connection);
			setRules(accepted.connection.rules ?? DEFAULT_RULES);
			setJobId(accepted.job_id);
			setProgress("Cloudflare setup has started");
			toast.success(
				action === "replace"
					? "Cloudflare API key replacement started"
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

	const beginOAuth = async () => {
		if (workerLimit === null || busy) return;
		setSubmitting(true);
		setSubmitError(null);
		try {
			const url = await authorizeCloudflareOAuth(workerLimit);
			window.location.assign(url);
		} catch (error) {
			if (mounted.current) {
				setSubmitError(error instanceof Error ? error.message : "Could not start Cloudflare sign-in.");
				setSubmitting(false);
			}
		}
	};

	const submit = async (action: "connect" | "replace") => {
		if (!capacity || !canConnect) return;
		const request: CloudflareCapacityConnectRequest = { max_workers: workerLimit! };
		if (apiKey.trim()) request.api_key = apiKey.trim();
		if (selectedAccountRequired) request.account_id = accountId;
		setSubmitting(true);
		setSubmitError(null);
		await startSetup(request, action);
	};

	const saveRules = async () => {
		if (!capacity?.configured || savingRules) return;
		setSavingRules(true);
		setRulesError(null);
		try {
			const status = await updateCloudflareCapacityRules(rules);
			if (!mounted.current) return;
			setCapacity(status);
			setRules(status.rules ?? rules);
			toast.success("Cloudflare start rules saved");
		} catch (error) {
			if (mounted.current) {
				setRulesError(
					error instanceof Error
						? error.message
						: "Could not save Cloudflare start rules.",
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
	const rulesDisabled = !capacity?.configured || savingRules || submitting;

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

	return (
		<Card>
			<CardHeader>
				<div className="flex flex-wrap items-center gap-2">
					<Cloud aria-hidden="true" className="size-5" />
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
								Cloudflare has verified this provider is ready. This does not report
								running workers.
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

						{capacity.oauth_available && (
							<Button
								type="button"
								disabled={busy || workerLimit === null}
								onClick={() => void beginOAuth()}
							>
								Sign In With Cloudflare
							</Button>
						)}

						{initialConnection && (
							<div className="space-y-5 border-t pt-5">
								<div className="space-y-2">
									<Label htmlFor="cloudflare-api-key">Cloudflare API Key</Label>
									<Input
										id="cloudflare-api-key"
										type="password"
										autoComplete="off"
										className="min-h-11"
										value={apiKey}
										disabled={busy}
										onChange={(event) => setApiKey(event.target.value)}
									/>
									<p className="text-sm text-muted-foreground">
										This key is write-only and is cleared after each setup attempt.
									</p>
								</div>
							</div>
						)}

						{capacity.status === "ready" && (
							<>
								<dl className="grid gap-4 border-t pt-5 text-sm sm:grid-cols-2">
									<div><dt className="text-muted-foreground">Memory Limit</dt><dd className="mt-1 font-medium">{memoryLimit ?? "4 GiB"} per worker (fixed)</dd></div>
									<div><dt className="text-muted-foreground">Worker Version</dt><dd className="mt-1 font-medium [overflow-wrap:anywhere]">{capacity.worker_version ?? "Unavailable"}</dd></div>
								</dl>
								<div className="space-y-2 border-t pt-5">
									<Label htmlFor="cloudflare-replace-api-key">Replace Cloudflare API Key</Label>
									<Input
										id="cloudflare-replace-api-key"
										type="password"
										autoComplete="off"
										className="min-h-11"
										value={apiKey}
										disabled={busy}
										onChange={(event) => setApiKey(event.target.value)}
									/>
									<p className="text-sm text-muted-foreground">
										Enter a new key only when replacing the saved key.
									</p>
								</div>
							</>
						)}

						{capacity.status !== "provisioning" && (
							<div className="flex flex-wrap items-center gap-3 border-t pt-5">
								<Button type="button" className="min-h-11" disabled={!canConnect} onClick={() => void submit("connect")}>
									{submitting && <Loader2 aria-hidden="true" className="mr-2 size-4 animate-spin motion-reduce:animate-none" />}
									{actionLabel}
								</Button>
								{capacity.status === "ready" && (
									<Button type="button" variant="outline" className="min-h-11" disabled={busy || !apiKey.trim() || workerLimit === null} onClick={() => void submit("replace")}>
										Replace API Key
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
		capacity, rules, setRules, rulesError, rulesDisabled, rulesDirty, savingRules, saveRules,
	} = state;

	return (
		<Card>
			<CardHeader>
				<CardTitle>Cloudflare Placement</CardTitle>
				<CardDescription>
					Set where Normal work runs. Fast Path stays local.
				</CardDescription>
			</CardHeader>
			<CardContent className="space-y-4">
				<div className="grid gap-4 sm:grid-cols-2">
					{PLACEMENT_FIELDS.map(({ field, label }) => (
						<div className="space-y-2" key={field}>
							<Label htmlFor={field}>{label}</Label>
							<Select
								value={rules[field] ?? "automatic"}
								disabled={rulesDisabled || !capacity?.active}
								onValueChange={(value) => {
									if (value === "automatic" || value === "prefer_cloudflare" || value === "require_cloudflare") {
										setRules((previous) => ({ ...previous, [field]: value }));
									}
								}}
							>
								<SelectTrigger id={field} className="min-h-11 w-full">
									<SelectValue />
								</SelectTrigger>
								<SelectContent>
									<SelectItem value="automatic">Automatic</SelectItem>
									<SelectItem value="prefer_cloudflare">Prefer Cloudflare</SelectItem>
									<SelectItem value="require_cloudflare">Require Cloudflare</SelectItem>
								</SelectContent>
							</Select>
						</div>
					))}
				</div>
				<p className="text-sm text-muted-foreground">
					Prefer Cloudflare uses ready Cloudflare capacity first. Require Cloudflare holds
					work in the queue until compatible Cloudflare capacity is available.
				</p>
				<div className="space-y-2 border-t pt-4">
					<h3 className="font-medium">Automatic Start Rules</h3>
					<SettingsToggleRow
						id="cloudflare-workflow-rules"
						label="Run Workflows and Services"
						description="Start supported Normal workflow and service work on Cloudflare when local workers are unavailable."
						checked={rules.workflows}
						disabled={rulesDisabled || (rules.workflow_placement ?? "automatic") !== "automatic"}
						onChange={(workflows) => setRules((current) => ({ ...current, workflows }))}
					/>
					<SettingsToggleRow
						id="cloudflare-agent-rules"
						label="Run Agents and Summaries"
						description="Start supported Normal agents and summaries on Cloudflare when local workers are unavailable."
						checked={rules.agents}
						disabled={rulesDisabled || (rules.agent_placement ?? "automatic") !== "automatic"}
						onChange={(agents) => setRules((current) => ({ ...current, agents }))}
					/>
					<SettingsToggleRow
						id="cloudflare-app-build-rules"
						label="Run App Builds"
						description="Start compatible App deployments and SDK updates on Cloudflare, including isolated builds that fit the worker profile."
						checked={rules.app_builds}
						disabled={rulesDisabled || (rules.app_build_placement ?? "automatic") !== "automatic"}
						onChange={(app_builds) => setRules((current) => ({ ...current, app_builds }))}
					/>
					<SettingsToggleRow
						id="cloudflare-other-job-rules"
						label="Run Other Jobs"
						description="Start other supported Normal jobs on Cloudflare when local workers are unavailable."
						checked={rules.other_jobs}
						disabled={rulesDisabled || (rules.other_job_placement ?? "automatic") !== "automatic"}
						onChange={(other_jobs) => setRules((current) => ({ ...current, other_jobs }))}
					/>
					<SettingsToggleRow
						id="cloudflare-prefer-kubernetes"
						label="Let Kubernetes Scale First"
						description="Let Kubernetes add worker capacity before Cloudflare starts selected Normal work."
						checked={rules.prefer_kubernetes}
						disabled={rulesDisabled}
						onChange={(prefer_kubernetes) => setRules((current) => ({ ...current, prefer_kubernetes }))}
					/>
				</div>
				<p className="text-sm text-muted-foreground">
					In Automatic mode, the start rules apply when local capacity is unavailable. With Cloudflare as the only provider, all compatible Normal work can start cloud workers.
				</p>
				{rulesError && <p role="alert" className="text-sm text-destructive [overflow-wrap:anywhere]">{rulesError}</p>}
				<Button type="button" variant="outline" className="min-h-11" disabled={rulesDisabled || !rulesDirty} onClick={() => void saveRules()}>
					{savingRules && <Loader2 aria-hidden="true" className="mr-2 size-4 animate-spin motion-reduce:animate-none" />}
					Save Cloudflare Rules
				</Button>
			</CardContent>
		</Card>
	);
}
