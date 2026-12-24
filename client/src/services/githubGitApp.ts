import { authFetch } from "@/lib/api-client";
import type { components, paths } from "@/lib/v1";

export type GitAppSetup = components["schemas"]["GitAppSetupResponse"];
export type GitAppRepository = components["schemas"]["GitAppRepository"];
export type SolutionGitSource = components["schemas"]["SolutionGitSource"];
type SourceList = components["schemas"]["SolutionGitSources"];
type ManifestRequest = components["schemas"]["GitAppManifestRequest"];
type ManifestResponse = components["schemas"]["GitAppManifestResponse"];
type ExistingRequest = components["schemas"]["GitAppExistingRequest"];
type AuthorizeResponse = components["schemas"]["GitAppAuthorizeResponse"];

async function request<T>(
	path: string,
	body?: unknown,
	method = "POST",
): Promise<T> {
	const response = await authFetch(
		path,
		body === undefined
			? undefined
			: {
					method,
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify(body),
				},
	);
	if (response.status === 204) return undefined as T;
	const data = await response.json();
	if (!response.ok)
		throw new Error(
			typeof data.detail === "string"
				? data.detail
				: "GitHub setup could not be completed.",
		);
	return data as T;
}

export const getGitAppSetup = (
	purpose: "workspace" | "solution" = "workspace",
) =>
	request<GitAppSetup | null>(
		"/api/github/app/setup" +
			(purpose === "solution" ? "?purpose=solution" : ""),
	);
export const deleteGitAppSetup = (setupId: string) =>
	request<void>(
		"/api/github/app/setup/" + encodeURIComponent(setupId),
		{},
		"DELETE",
	);
export const listSolutionGitSources = (organizationId: string | null) =>
	request<SourceList>(
		"/api/github/app/solution-sources?organization_id=" +
			encodeURIComponent(organizationId ?? "GLOBAL"),
	);
export const disconnectSolutionGitSource = (
	sourceId: string,
	organizationId: string | null,
) =>
	request<void>(
		"/api/github/app/solution-sources/" +
			encodeURIComponent(sourceId) +
			"?organization_id=" +
			encodeURIComponent(organizationId ?? "GLOBAL"),
		{},
		"DELETE",
	);
export const reuseSolutionGitApp = (
	organizationId: string | null,
	sourceId?: string,
) =>
	request<GitAppSetup>("/api/github/app/reuse", {
		organization_id: organizationId,
		source_id: sourceId ?? null,
	});
export const removeSolutionGitSource = (
	sourceId: string,
	organizationId: string | null,
) =>
	request<void>(
		"/api/github/app/solution-sources/" +
			encodeURIComponent(sourceId) +
			"/credentials?organization_id=" +
			encodeURIComponent(organizationId ?? "GLOBAL"),
		{},
		"DELETE",
	);
export const createGitApp = (body: ManifestRequest) =>
	request<ManifestResponse>("/api/github/app/manifest", body);
export const configureExistingGitApp = (body: ExistingRequest) =>
	request<GitAppSetup>("/api/github/app/existing", body);
export const authorizeGitApp = (setup_id: string) =>
	request<AuthorizeResponse>("/api/github/app/authorize", { setup_id });
export const refreshGitAppInstallations = (setup_id: string) =>
	request<GitAppSetup>("/api/github/app/installations", { setup_id });
export const listGitAppRepositories = (
	setup_id: string,
	installation_id: number,
) =>
	request<GitAppSetup>("/api/github/app/repositories", {
		setup_id,
		installation_id,
	});
export const selectGitAppRepository = (
	setup_id: string,
	installation_id: number,
	repository_id: number,
	name?: string,
) =>
	request<GitAppSetup>("/api/github/app/select", {
		setup_id,
		installation_id,
		repository_id,
		...(name ? { name } : {}),
	});

export function takeGitAppCallback(): { code: string; state: string } | null {
	const url = new URL(window.location.href);
	const code = url.searchParams.get("code");
	const state = url.searchParams.get("state");
	const error = url.searchParams.get("error");
	for (const key of [
		"code",
		"state",
		"error",
		"error_description",
		"installation_id",
		"setup_action",
	])
		url.searchParams.delete(key);
	window.history.replaceState(
		window.history.state,
		"",
		url.pathname + url.search + url.hash,
	);
	if (error)
		throw new Error(
			"GitHub authorization was cancelled. Your current connection is unchanged.",
		);
	return code && state ? { code, state } : null;
}

export function completeGitAppCallback(callback: {
	code: string;
	state: string;
}) {
	const path = callback.state.startsWith("manifest.")
		? "/api/github/app/manifest/complete"
		: "/api/github/app/authorize/complete";
	return request<GitAppSetup>(path, callback);
}

export function submitGitAppManifest(result: ManifestResponse) {
	const target = new URL(result.registration_url);
	if (
		target.origin !== "https://github.com" ||
		!/^\/(?:settings\/apps\/new|organizations\/[A-Za-z0-9-]+\/settings\/apps\/new)$/.test(
			target.pathname,
		)
	)
		throw new Error("Invalid GitHub registration destination.");
	const form = document.createElement("form");
	form.method = "POST";
	form.action = target.href;
	const input = document.createElement("input");
	input.type = "hidden";
	input.name = "manifest";
	input.value = JSON.stringify(result.manifest);
	form.append(input);
	document.body.append(form);
	form.submit();
	form.remove();
}

export function openGitAppAuthorization(url: string) {
	const target = new URL(url);
	if (
		target.origin !== "https://github.com" ||
		target.pathname !== "/login/oauth/authorize"
	)
		throw new Error("Invalid GitHub authorization destination.");
	window.location.assign(target.href);
}

export const getInstallationSettings = (id: string, scope: string | null) =>
	request<components["schemas"]["GitHubInstallationSettings"]>(
		"/api/github/connections/" +
			encodeURIComponent(id) +
			"/installation?organization_id=" +
			encodeURIComponent(scope ?? "GLOBAL"),
	);
export const listGitHubConnections = () =>
	request<components["schemas"]["GitHubConnections"]>(
		"/api/github/connections?all_scopes=true",
	);
export const renameGitHubConnection = (
	id: string,
	scope: string | null,
	name: string,
) =>
	request<void>(
		"/api/github/connections/" +
			encodeURIComponent(id) +
			"?organization_id=" +
			encodeURIComponent(scope ?? "GLOBAL"),
		{ name },
		"PATCH",
	);
export const prepareWorkspaceConnection = (id: string, repository: string) =>
	request<GitAppSetup>(
		"/api/github/connections/" + encodeURIComponent(id) + "/workspace",
		{ repository },
	);
export function listGitHubRefs(
	repoUrl: string,
	organizationId?: string | null,
	sourceId?: string | null,
) {
	const query = new URLSearchParams({ repository_url: repoUrl });
	if (organizationId !== undefined)
		query.set("organization_id", organizationId ?? "");
	if (sourceId) query.set("source_id", sourceId);
	return request<
		paths["/api/solutions/git-references"]["get"]["responses"][200]["content"]["application/json"]
	>("/api/solutions/git-references?" + query);
}

export function saveGitAppConnection(
	body: components["schemas"]["GitAppConnectionRequest"],
) {
	return request<SolutionGitSource>("/api/github/connections/app", body);
}

export function saveSolutionToken(
	scope: string | null,
	name: string,
	repository: string,
	token: string,
) {
	return request<SolutionGitSource>("/api/github/connections/token", {
		organization_id: scope,
		name,
		repository,
		token,
	} satisfies components["schemas"]["SolutionTokenRequest"]);
}

export function configureGitAppWebhook(
	sourceId: string,
	scope: string | null,
	webhookSecret: string,
) {
	return request<components["schemas"]["GitAppWebhookSetupResponse"]>(
		"/api/github/app/webhook",
		{
			source_id: sourceId,
			organization_id: scope,
			webhook_secret: webhookSecret,
		} satisfies components["schemas"]["GitAppWebhookSetupRequest"],
	);
}
