import { useCallback, useEffect, useMemo, useState } from "react";
import { WorkloadIdentitySettingsLink } from "@/components/oauth/WorkloadIdentitySettingsLink";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import { useWorkloadIdentityChanges } from "@/hooks/useWorkloadIdentityChanges";
import { authFetch } from "@/lib/api-client";
import type { components } from "@/lib/v1";

export type AssertionSource =
	components["schemas"]["OAuthAssertionSourcePublic"];

interface AssertionSourceSelectorProps {
	mcpServerId: string;
	organizationId: string | null;
	serverUrl?: string;
	serverUrlOverride?: string | null;
	workloadIdentityIncompatibility?: string | null;
	workloadIdentityTokenEndpoint?: string | null;
	workloadIdentityScope?: string | null;
	value: string | null;
	onValueChange: (source: AssertionSource | null) => void;
	onSourceResolved?: (source: AssertionSource) => void;
	disabled?: boolean;
}

function sourceLoadError(response: Response): Promise<string> {
	return response
		.json()
		.then((body: { detail?: unknown }) =>
			typeof body.detail === "string"
				? body.detail
				: "Could not load identity sources.",
		)
		.catch(() => "Could not load identity sources.");
}

/**
 * Selects a deployment-owned workload JWT source without exposing its
 * assertion or file location to the browser.
 */
export function AssertionSourceSelector({
	mcpServerId,
	organizationId,
	serverUrl = "",
	serverUrlOverride = null,
	workloadIdentityIncompatibility = null,
	workloadIdentityTokenEndpoint = null,
	workloadIdentityScope = null,
	value,
	onValueChange,
	onSourceResolved,
	disabled = false,
}: AssertionSourceSelectorProps) {
	const [sources, setSources] = useState<AssertionSource[]>([]);
	const [isLoading, setIsLoading] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [reloadToken, setReloadToken] = useState(0);
	const eligibilityKey = `${mcpServerId}\u0000${organizationId ?? ""}\u0000${serverUrlOverride ?? ""}`;
	const [loadedEligibilityKey, setLoadedEligibilityKey] = useState<string | null>(
		null,
	);
	const workloadIdentityUnavailable = !!workloadIdentityIncompatibility;
	const effectiveServerUrl = serverUrlOverride || serverUrl;

	useEffect(() => {
		if (!organizationId || workloadIdentityUnavailable) return;

		const controller = new AbortController();
		const params = new URLSearchParams({
			mcp_server_id: mcpServerId,
			organization_id: organizationId,
		});
		if (serverUrlOverride) {
			params.set("server_url_override", serverUrlOverride);
		}
		const loadSources = async () => {
			setIsLoading(true);
			setError(null);
			try {
				const response = await authFetch(
					`/api/mcp-connections/assertion-sources?${params}`,
					{ signal: controller.signal },
				);
				if (!response.ok) {
					throw new Error(await sourceLoadError(response));
				}
				const nextSources = (await response.json()) as AssertionSource[];
				if (!controller.signal.aborted) {
					setSources(nextSources);
					setLoadedEligibilityKey(eligibilityKey);
				}
			} catch (nextError) {
				if (controller.signal.aborted) return;
				setSources([]);
				setLoadedEligibilityKey(null);
				setError(
					nextError instanceof Error
						? nextError.message
						: "Could not load identity sources.",
				);
			} finally {
				if (!controller.signal.aborted) setIsLoading(false);
			}
		};
		void loadSources();

		return () => controller.abort();
	}, [
		eligibilityKey,
		mcpServerId,
		organizationId,
		reloadToken,
		serverUrlOverride,
		workloadIdentityUnavailable,
	]);

	const refreshSources = useCallback(() => setReloadToken((token) => token + 1), []);
	useWorkloadIdentityChanges(
		refreshSources,
		!!organizationId && !workloadIdentityUnavailable,
	);
	useEffect(() => {
		if (!organizationId || workloadIdentityUnavailable) return;
		function reloadWhenVisible() {
			if (!document.hidden) refreshSources();
		}
		document.addEventListener("visibilitychange", reloadWhenVisible);
		return () => document.removeEventListener("visibilitychange", reloadWhenVisible);
	}, [organizationId, refreshSources, workloadIdentityUnavailable]);

	const selectedSource = useMemo(
		() =>
			loadedEligibilityKey === eligibilityKey
				? sources.find((source) => source.id === value) ?? null
				: null,
		[eligibilityKey, loadedEligibilityKey, sources, value],
	);
	const visibleSources =
		loadedEligibilityKey === eligibilityKey ? sources : [];
	const activeError = organizationId ? error : null;
	const savedSourceUnavailable =
		!!value &&
		!workloadIdentityUnavailable &&
		loadedEligibilityKey === eligibilityKey &&
		!isLoading &&
		!activeError &&
		!selectedSource;
	useEffect(() => {
		if (selectedSource) onSourceResolved?.(selectedSource);
	}, [onSourceResolved, selectedSource]);

	return (
		<div className="space-y-3">
			<div className="space-y-2">
				<Label htmlFor="assertion_source_id">Identity Source</Label>
				{workloadIdentityIncompatibility ? (
					<Alert variant="destructive">
						<AlertTitle>Workload JWT unavailable</AlertTitle>
						<AlertDescription>
							{workloadIdentityIncompatibility}
						</AlertDescription>
					</Alert>
				) : null}

				{isLoading && !workloadIdentityUnavailable ? (
					<p role="status" className="text-sm text-muted-foreground">
						Loading identity sources…
					</p>
				) : null}
				{activeError && !workloadIdentityUnavailable ? (
					<Alert variant="destructive">
						<AlertDescription>{activeError}</AlertDescription>
						<Button
							type="button"
							variant="outline"
							className="mt-3 min-h-11"
							disabled={disabled}
							onClick={() => setReloadToken((token) => token + 1)}
						>
							Retry identity sources
						</Button>
					</Alert>
				) : null}
				{!organizationId ? (
					<p className="text-sm text-muted-foreground">
						Select an organization to view available identity sources.
					</p>
				) : !workloadIdentityUnavailable &&
				  !isLoading &&
				  !activeError &&
				  visibleSources.length === 0 ? (
					<p className="text-sm text-muted-foreground">
						No workload identities are available for this connection.
					</p>
				) : null}
				<Select
					value={value ?? undefined}
					onValueChange={(id) =>
						onValueChange(
							visibleSources.find((source) => source.id === id) ?? null,
						)
					}
					disabled={
						disabled ||
							workloadIdentityUnavailable ||
						isLoading ||
						!!activeError ||
						visibleSources.length === 0
					}
				>
					<SelectTrigger
						id="assertion_source_id"
						className="min-h-11 w-full"
					>
						<SelectValue placeholder="Select identity source..." />
					</SelectTrigger>
					<SelectContent>
						{visibleSources.map((source) => (
							<SelectItem key={source.id} value={source.id}>
								{source.name}
							</SelectItem>
						))}
					</SelectContent>
				</Select>
				{!workloadIdentityUnavailable ? (
					<WorkloadIdentitySettingsLink
						allowedUse={{
							kind: "mcp",
							organizationId,
							resourceUrl: effectiveServerUrl,
						}}
						tokenEndpoint={workloadIdentityTokenEndpoint}
						scope={workloadIdentityScope}
					/>
				) : null}
			</div>

			{savedSourceUnavailable ? (
				<Alert variant="destructive">
					<AlertTitle>Identity Source Unavailable</AlertTitle>
					<AlertDescription className="[overflow-wrap:anywhere]">
						The saved identity source ({value}) is no longer available from
						your deployment. Select another source or switch to a client
						secret before saving.
					</AlertDescription>
				</Alert>
			) : null}

			{selectedSource ? (
				<dl className="grid gap-3 text-sm">
					<div>
						<dt className="text-muted-foreground">Client ID</dt>
						<dd className="break-all font-mono text-xs">{selectedSource.client_id}</dd>
					</div>
					<div>
						<dt className="text-muted-foreground">Token Endpoint</dt>
						<dd className="break-all font-mono text-xs">{selectedSource.token_endpoint}</dd>
					</div>
				</dl>
			) : null}
		</div>
	);
}
