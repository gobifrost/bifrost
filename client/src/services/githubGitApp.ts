import { authFetch } from "@/lib/api-client";
import type { components, paths } from "@/lib/v1";

export type GitAppSetup = components["schemas"]["GitAppSetupResponse"];
export type GitAppRepository = components["schemas"]["GitAppRepository"];
export type SolutionGitSource = components["schemas"]["SolutionGitSource"];
type SourceList = components["schemas"]["SolutionGitSources"];
type ManifestRequest = components["schemas"]["GitAppManifestRequest"];
type ManifestResponse = components["schemas"]["GitAppManifestResponse"];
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
	request<components["schemas"]["GitAppSetupHistory"] | null>(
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
export const authorizeGitApp = (
	setup_id: string,
	replacement?: components["schemas"]["GitAppReplacementCredentials"],
) =>
	request<AuthorizeResponse>("/api/github/app/authorize", {
		setup_id,
		replacement,
	});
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

// GitHub returns an OAuth code directly for new Apps. Older Apps may
// return to their setup URL first. Continue only the flow started in this tab.
const pendingInstall = "github.pending-install";

export async function gitAppInstallationUrl(setup: GitAppSetup) {
	if (
		!setup.install_url ||
		!/^https:\/\/github\.com\/apps\/[A-Za-z0-9_-]+\/installations\/new$/.test(
			setup.install_url,
		)
	)
		throw new Error(
			"GitHub did not return an installation link for this App.",
		);
	const { authorization_url } = await authorizeGitApp(setup.setup_id);
	const state = new URL(authorization_url).searchParams.get("state");
	if (!state?.startsWith("oauth."))
		throw new Error("GitHub authorization could not be started.");
	const install = new URL(setup.install_url);
	install.searchParams.set("state", state);
	sessionStorage.setItem(
		pendingInstall,
		new URLSearchParams({ state, setup_id: setup.setup_id }).toString(),
	);
	return install.href;
}

export async function takeGitAppCallback() {
	const url = new URL(window.location.href);
	const code = url.searchParams.get("code");
	const state = url.searchParams.get("state");
	const error = url.searchParams.get("error");
	const installation = url.searchParams.get("installation_id");
	const pending = new URLSearchParams(
		sessionStorage.getItem(pendingInstall) ?? "",
	);
	const installing = !!state && pending.get("state") === state;
	if (installing) sessionStorage.removeItem(pendingInstall);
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
	if (!installing) return code && state ? { code, state } : null;
	const setupId = pending.get("setup_id");
	if (!code && installation && setupId) {
		await continueGitAppInstallation(setupId, state, installation);
		return null;
	}
	if (!code) return null;
	const selected = pending.get("installation") ?? installation;
	return selected
		? { code, state, installation: Number(selected) }
		: { code, state };
}

async function continueGitAppInstallation(
	setupId: string,
	state: string,
	installation: string,
) {
	const body: components["schemas"]["GitAppAuthorizeRequest"] = {
		setup_id: setupId,
		installation_state: state,
	};
	const { authorization_url } = await request<AuthorizeResponse>(
		"/api/github/app/authorize",
		body,
	);
	const fresh = new URL(authorization_url).searchParams.get("state");
	if (!fresh?.startsWith("oauth.") || fresh === state)
		throw new Error("GitHub did not return a fresh authorization.");
	sessionStorage.setItem(
		pendingInstall,
		new URLSearchParams({ state: fresh, installation }).toString(),
	);
	openGitAppAuthorization(authorization_url);
}

export function completeGitAppCallback(callback: {
	code: string;
	state: string;
	installation?: number;
}) {
	const path = callback.state.startsWith("manifest.")
		? "/api/github/app/manifest/complete"
		: "/api/github/app/authorize/complete";
	return request<GitAppSetup>(path, {
		code: callback.code,
		state: callback.state,
	});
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
