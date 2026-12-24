import { beforeEach, describe, expect, it, vi } from "vitest";
import { authFetch } from "@/lib/api-client";
import {
	getGitAppSetup,
	gitAppInstallationUrl,
	getInstallationSettings,
	saveGitAppConnection,
	saveSolutionToken,
	configureGitAppWebhook,
	listGitHubConnections,
	renameGitHubConnection,
	prepareWorkspaceConnection,
	listGitHubRefs,
	deleteGitAppSetup,
	listSolutionGitSources,
	disconnectSolutionGitSource,
	removeSolutionGitSource,
	reuseSolutionGitApp,
	createGitApp,
	authorizeGitApp,
	refreshGitAppInstallations,
	completeGitAppCallback,
	takeGitAppCallback,
	submitGitAppManifest,
	openGitAppAuthorization,
} from "./githubGitApp";

vi.mock("@/lib/api-client", () => ({ authFetch: vi.fn() }));

beforeEach(() => {
	vi.resetAllMocks();
	window.history.replaceState({}, "", "/settings/github");
});

describe("GitHub App setup service", () => {
	it("uses authenticated requests for each setup transition", async () => {
		vi.mocked(authFetch).mockImplementation(
			async () =>
				new Response(JSON.stringify({ stage: "authorization" })),
		);
		await getGitAppSetup();
		await createGitApp({
			purpose: "workspace",
			connect_installations: false,
			allow_workspace_write: true,
			owner: "org",
			name: "App",
			owner_type: "organization",
			public: false,
			workflows: false,
		});
		await authorizeGitApp("setup", undefined, true);
		await refreshGitAppInstallations("setup");
		await completeGitAppCallback({ state: "manifest.state", code: "code" });
		await completeGitAppCallback({ state: "oauth.state", code: "code" });
		expect(vi.mocked(authFetch).mock.calls.map((call) => call[0])).toEqual([
			"/api/github/app/setup",
			"/api/github/app/manifest",
			"/api/github/app/authorize",
			"/api/github/app/installations",
			"/api/github/app/manifest/complete",
			"/api/github/app/authorize/complete",
		]);
		expect(
			JSON.parse(vi.mocked(authFetch).mock.calls[2][1]?.body as string),
		).toEqual({ setup_id: "setup", connect_installations: true });
	});

	it("clears callback secrets before passing them to the API", async () => {
		window.history.replaceState(
			{},
			"",
			"/settings/github?code=one-use&state=manifest.state&installation_id=9",
		);
		expect(await takeGitAppCallback()).toEqual({
			code: "one-use",
			state: "manifest.state",
		});
		expect(window.location.search).toBe("");
		expect(await takeGitAppCallback()).toBeNull();
	});

	it("reports denial after removing the callback query", async () => {
		window.history.replaceState(
			{},
			"",
			"/settings/github?error=access_denied&state=oauth.state",
		);
		await expect(takeGitAppCallback()).rejects.toThrow("cancelled");
		expect(window.location.search).toBe("");
	});

	it("sends the manifest as a form POST without credentials", () => {
		const submit = vi
			.spyOn(HTMLFormElement.prototype, "submit")
			.mockImplementation(function (this: HTMLFormElement) {
				expect(this.method.toLowerCase()).toBe("post");
				expect(this.action).toBe(
					"https://github.com/settings/apps/new?state=state",
				);
				expect(new FormData(this).get("manifest")).toBe(
					'{"name":"App"}',
				);
			});
		submitGitAppManifest({
			registration_saved: false,
			allow_workspace_write: true,
			purpose: "workspace",
			setup_id: "id",
			stage: "registration",
			expires_at: "later",
			installations: [],
			repositories: [],
			registration_url:
				"https://github.com/settings/apps/new?state=state",
			manifest: { name: "App" },
		});
		expect(submit).toHaveBeenCalledOnce();
		expect(document.querySelector("form")).toBeNull();
	});

	it("rejects external registration and authorization destinations", () => {
		expect(() =>
			submitGitAppManifest({
				registration_saved: false,
				allow_workspace_write: true,
				purpose: "workspace",
				setup_id: "id",
				stage: "registration",
				expires_at: "later",
				installations: [],
				repositories: [],
				registration_url: "https://evil.example/settings/apps/new",
				manifest: {},
			}),
		).toThrow("Invalid");
		expect(() =>
			openGitAppAuthorization(
				"https://evil.example/login/oauth/authorize",
			),
		).toThrow("Invalid");
	});

	it("reports actionable provider errors", async () => {
		vi.mocked(authFetch).mockResolvedValue(
			new Response(JSON.stringify({ detail: "Authorize again" }), {
				status: 403,
			}),
		);
		await expect(getGitAppSetup()).rejects.toThrow("Authorize again");
	});
});

it("selects an explicit source scope and disconnects without exposing credentials", async () => {
	vi.mocked(authFetch).mockImplementation(
		async () => new Response(JSON.stringify({ sources: [] })),
	);
	await getGitAppSetup("solution");
	await listSolutionGitSources(null);
	await reuseSolutionGitApp("org", "source");
	vi.mocked(authFetch).mockResolvedValue(new Response(null, { status: 204 }));
	await disconnectSolutionGitSource("source", null);
	await deleteGitAppSetup("setup");
	await removeSolutionGitSource("source", null);
	expect(vi.mocked(authFetch).mock.calls.map((call) => call[0])).toEqual([
		"/api/github/app/setup?purpose=solution",
		"/api/github/app/solution-sources?organization_id=GLOBAL",
		"/api/github/app/reuse",
		"/api/github/app/solution-sources/source?organization_id=GLOBAL",
		"/api/github/app/setup/setup",
		"/api/github/app/solution-sources/source/credentials?organization_id=GLOBAL",
	]);
	expect(
		JSON.parse(vi.mocked(authFetch).mock.calls[2][1]?.body as string),
	).toEqual({ organization_id: "org", source_id: "source" });
	expect(vi.mocked(authFetch).mock.calls[3][1]?.method).toBe("DELETE");
	expect(vi.mocked(authFetch).mock.calls[4][1]?.method).toBe("DELETE");
	expect(vi.mocked(authFetch).mock.calls[5][1]?.method).toBe("DELETE");
});

it("lists authorized connections together and scopes mutations and reference queries", async () => {
	vi.mocked(authFetch).mockImplementation(async () => Response.json({}));
	await listGitHubConnections();
	await renameGitHubConnection("id", "org", "Team");
	await prepareWorkspaceConnection("id", "org/project");
	await listGitHubRefs("https://github.com/org/project", null, "id");
	await listGitHubRefs("https://github.com/org/public");
	expect(vi.mocked(authFetch).mock.calls.map(([path]) => path)).toEqual([
		"/api/github/connections?all_scopes=true",
		"/api/github/connections/id?organization_id=org",
		"/api/github/connections/id/workspace",
		"/api/solutions/git-references?repository_url=https%3A%2F%2Fgithub.com%2Forg%2Fproject&organization_id=&source_id=id",
		"/api/solutions/git-references?repository_url=https%3A%2F%2Fgithub.com%2Forg%2Fpublic",
	]);
});

it("keeps Solution credentials in scoped request bodies", async () => {
	vi.mocked(authFetch).mockImplementation(async () => Response.json({}));
	await saveSolutionToken(null, "Catalog", "team/repo", "fixture-only");
	await configureGitAppWebhook("source", "org", "fixture-only");
	const requests = vi
		.mocked(authFetch)
		.mock.calls.map(([path, options]) => [
			path,
			JSON.parse(options?.body as string),
		]);
	expect(requests).toEqual([
		[
			"/api/github/connections/token",
			{
				organization_id: null,
				name: "Catalog",
				repository: "team/repo",
				token: "fixture-only",
			},
		],
		[
			"/api/github/app/webhook",
			{
				source_id: "source",
				organization_id: "org",
				webhook_secret: "fixture-only",
			},
		],
	]);
});

it("saves only an explicit setup, installation and Bifrost scope", async () => {
	vi.mocked(authFetch).mockResolvedValue(new Response("{}"));
	const body = {
		setup_id: "draft",
		installation_id: 7,
		organization_id: null,
		allow_workspace_write: false,
	};
	await saveGitAppConnection(body);
	expect(authFetch).toHaveBeenCalledWith(
		"/api/github/connections/app",
		expect.objectContaining({ method: "POST", body: JSON.stringify(body) }),
	);
});

it("looks up the installation for the selected connection and scope", async () => {
	const url =
		"https://github.com/organizations/team/settings/installations/42";
	vi.mocked(authFetch).mockResolvedValue(
		new Response(JSON.stringify({ url })),
	);
	expect(await getInstallationSettings("source", "org")).toEqual({ url });
	expect(authFetch).toHaveBeenCalledWith(
		"/api/github/connections/source/installation?organization_id=org",
		undefined,
	);
});

it("sends replacement credentials only in the authenticated authorization body", async () => {
	vi.mocked(authFetch).mockResolvedValue(
		new Response(
			JSON.stringify({
				authorization_url: "https://github.com/login/oauth/authorize",
			}),
		),
	);
	const replacement = { private_key: "fixture", client_secret: "fixture" };
	await authorizeGitApp("legacy", replacement);
	expect(authFetch).toHaveBeenCalledWith(
		"/api/github/app/authorize",
		expect.objectContaining({
			method: "POST",
			body: JSON.stringify({ setup_id: "legacy", replacement }),
		}),
	);
});

it("binds the installation return to this tab's signed OAuth state and consumes it once", async () => {
	vi.mocked(authFetch).mockResolvedValueOnce(
		Response.json({
			authorization_url:
				"https://github.com/login/oauth/authorize?state=oauth.signed",
		}),
	);
	const link = await gitAppInstallationUrl({
		setup_id: "setup",
		purpose: "solution",
		registration_saved: true,
		allow_workspace_write: false,
		stage: "authorization",
		expires_at: "later",
		repositories: [],
		installations: [],
		install_url: "https://github.com/apps/example/installations/new",
	});
	expect(link).toBe(
		"https://github.com/apps/example/installations/new?state=oauth.signed",
	);
	const callback = (state: string) => {
		window.history.replaceState(
			{},
			"",
			"/settings/github?code=one&installation_id=22&state=" + state,
		);
		return takeGitAppCallback();
	};
	expect(await callback("oauth.other")).not.toHaveProperty("installation");
	expect(await callback("oauth.signed")).toEqual({
		code: "one",
		state: "oauth.signed",
		installation: 22,
	});
	expect(await callback("oauth.signed")).not.toHaveProperty("installation");
});

it("continues an older installation through GitHub consent and keeps the selected account", async () => {
	const authorization_url =
		"https://github.com/login/oauth/authorize?state=oauth.older";
	vi.mocked(authFetch).mockResolvedValueOnce(
		Response.json({ authorization_url }),
	);
	await gitAppInstallationUrl({
		setup_id: "old",
		purpose: "solution",
		registration_saved: false,
		allow_workspace_write: false,
		stage: "authorization",
		expires_at: "later",
		repositories: [],
		installations: [],
		install_url: "https://github.com/apps/example/installations/new",
	});
	const fresh = "https://github.com/login/oauth/authorize?state=oauth.fresh";
	vi.mocked(authFetch).mockResolvedValueOnce(
		Response.json({ authorization_url: fresh }),
	);
	const assign = vi.fn();
	const href = new URL(
		"/settings/github?state=oauth.older&installation_id=34",
		window.location.href,
	).href;
	vi.stubGlobal("location", { href, assign });
	try {
		expect(await takeGitAppCallback()).toBeNull();
		expect(assign).toHaveBeenCalledWith(fresh);
		expect(authFetch).toHaveBeenLastCalledWith(
			"/api/github/app/authorize",
			expect.objectContaining({
				body: JSON.stringify({
					setup_id: "old",
					installation_state: "oauth.older",
					connect_installations: false,
				}),
			}),
		);
	} finally {
		vi.unstubAllGlobals();
	}
	window.history.replaceState(
		{},
		"",
		"/settings/github?state=oauth.fresh&code=one",
	);
	expect(await takeGitAppCallback()).toEqual({
		state: "oauth.fresh",
		code: "one",
		installation: 34,
	});
});

it("does not redirect or reuse the installation after the API rejects the callback", async () => {
	const authorization_url =
		"https://github.com/login/oauth/authorize?state=oauth.expired";
	vi.mocked(authFetch)
		.mockResolvedValueOnce(Response.json({ authorization_url }))
		.mockResolvedValueOnce(
			Response.json({ detail: "Expired callback" }, { status: 403 }),
		);
	await gitAppInstallationUrl({
		setup_id: "old",
		purpose: "solution",
		registration_saved: false,
		allow_workspace_write: false,
		stage: "authorization",
		expires_at: "later",
		repositories: [],
		installations: [],
		install_url: "https://github.com/apps/example/installations/new",
	});
	const assign = vi.fn();
	const href = new URL(
		"/settings/github?state=oauth.expired&installation_id=34",
		window.location.href,
	).href;
	vi.stubGlobal("location", { href, assign });
	try {
		await expect(takeGitAppCallback()).rejects.toThrow("Expired callback");
		expect(await takeGitAppCallback()).toBeNull();
		expect(assign).not.toHaveBeenCalled();
		expect(authFetch).toHaveBeenCalledTimes(2);
	} finally {
		vi.unstubAllGlobals();
	}
});

it("only requests all installed accounts on explicit sync", async () => {
	vi.mocked(authFetch).mockImplementation(async () => Response.json({}));
	await reuseSolutionGitApp("org", "source", true, true);
	expect(
		JSON.parse(vi.mocked(authFetch).mock.calls[0][1]?.body as string),
	).toEqual({
		source_id: "source",
		organization_id: "org",
		sync_installed_accounts: true,
		repair_webhook: true,
	});
});
