import { useQuery } from "@tanstack/react-query";

import { authFetch } from "@/lib/api-client";
import { ApiError, parseApiError } from "@/lib/api-error";
import type { components } from "@/lib/v1";

export type RunRetentionStatus = components["schemas"]["RunRetentionStatus"];
export type RunRetentionSettingsUpdate =
	components["schemas"]["RunRetentionSettingsUpdate"];
export type RunRetentionPreview = components["schemas"]["RunRetentionPreview"];
export type RunRetentionPublic = components["schemas"]["RunRetentionPublic"];
export type PlatformJobAccepted = components["schemas"]["PlatformJobAccepted"];
export type PlatformJobPublic = components["schemas"]["PlatformJobPublic"];
export type RunPayloadExportRequest =
	components["schemas"]["RunPayloadExportRequest"];

/**
 * The fields of a dry run's result that the settings card shows. The job's
 * `result` is untyped in the OpenAPI schema; the server builds it in
 * `api/src/services/run_retention/deleter.py::plan_run_retention`.
 */
export interface RunRetentionPlan {
	workflow_runs: number;
	agent_runs: number;
	events: number;
	payloads_to_archive: number;
	payload_bytes: number;
	archived_payloads_to_expire: number;
}

/** The server's reason for a refused request, with its status code. */
async function requestError(response: Response): Promise<ApiError> {
	const body = await response.json().catch(() => null);
	return body && typeof body === "object" && "detail" in body
		? parseApiError(body, response.status)
		: new ApiError(
				`Run retention request failed: ${response.statusText}`,
				response.status,
			);
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
	const response = await authFetch(url, init);
	if (!response.ok) throw await requestError(response);
	return response.json() as Promise<T>;
}

function sendJson(body: unknown, method: "POST" | "PUT"): RequestInit {
	return {
		method,
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify(body),
	};
}

export function getRunRetention(): Promise<RunRetentionStatus> {
	return request("/api/maintenance/run-retention/settings");
}

export function updateRunRetention(
	body: RunRetentionSettingsUpdate,
): Promise<RunRetentionStatus> {
	return request(
		"/api/maintenance/run-retention/settings",
		sendJson(body, "PUT"),
	);
}

/** What a complete run-and-payload policy would do at the next daily run. */
export function previewRunRetention(
	settings: RunRetentionSettingsUpdate,
): Promise<RunRetentionPreview> {
	const params = new URLSearchParams();
	if (settings.days !== null) params.set("days", String(settings.days));
	if (settings.payload_days != null)
		params.set("payload_days", String(settings.payload_days));
	if (!settings.archive_follow_retention) {
		params.set("archive_follow_retention", "false");
		if (settings.archive_days != null)
			params.set("archive_days", String(settings.archive_days));
	}
	const query = params.size > 0 ? `?${params}` : "";
	return request(`/api/maintenance/run-retention/preview${query}`);
}

export function startRunRetention(
	dryRun: boolean,
): Promise<PlatformJobAccepted> {
	return request(
		"/api/maintenance/run-retention/run",
		sendJson({ dry_run: dryRun }, "POST"),
	);
}

export function createRunPayloadExport(
	body: RunPayloadExportRequest,
): Promise<PlatformJobPublic> {
	return request(
		"/api/maintenance/run-retention/export",
		sendJson(body, "POST"),
	);
}

export function runPayloadExportDownloadPath(jobId: string): string {
	return `/api/maintenance/run-retention/export/${jobId}`;
}

export async function downloadRunPayloadExport(
	jobId: string,
	filename: string,
): Promise<void> {
	const response = await authFetch(runPayloadExportDownloadPath(jobId));
	if (!response.ok) throw await requestError(response);
	const blobUrl = URL.createObjectURL(await response.blob());
	try {
		const anchor = document.createElement("a");
		anchor.href = blobUrl;
		anchor.download = filename;
		anchor.click();
	} finally {
		URL.revokeObjectURL(blobUrl);
	}
}

export const RUN_RETENTION_DAYS_QUERY_KEY = ["run-retention"] as const;

/**
 * The days finished runs are kept: `null` keeps them forever and `undefined`
 * means the setting has not loaded. It changes only when an admin saves the
 * setting, and that save invalidates the query.
 */
export function useRunRetentionDays(): number | null | undefined {
	const query = useQuery({
		queryKey: RUN_RETENTION_DAYS_QUERY_KEY,
		queryFn: () => request<RunRetentionPublic>("/api/run-retention"),
		staleTime: Infinity,
	});
	return query.data?.days;
}
