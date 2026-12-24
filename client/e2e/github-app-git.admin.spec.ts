import type { Page } from "@playwright/test";
import { test, expect } from "./fixtures/api-fixture";

async function mockGitHubConsent(page: Page, access: "read" | "write") {
	const origin = new URL(page.url()).origin;
	await page.route(
		"https://github.com/organizations/*/settings/apps/new?*",
		async (route) => {
			const url = new URL(route.request().url());
			const manifest = JSON.parse(
				new URLSearchParams(route.request().postData() ?? "").get(
					"manifest",
				) ?? "{}",
			);
			expect(manifest.default_permissions).toEqual({ contents: access });
			expect(manifest.public).toBe(false);
			expect(manifest.request_oauth_on_install).toBe(true);
			expect(manifest.hook_attributes.active).toBe(true);
			expect(manifest.hook_attributes.url).toMatch(
				/\/api\/github\/webhook$/,
			);
			expect(manifest.default_events).toEqual(["push", "release"]);
			expect(manifest.hook_attributes).not.toHaveProperty("secret");
			await route.fulfill({
				status: 302,
				headers: {
					location: `${origin}/settings/github?code=fixture-manifest-${access}&state=${encodeURIComponent(url.searchParams.get("state") ?? "")}`,
				},
			});
		},
	);
	await page.route(
		"https://github.com/login/oauth/authorize?*",
		async (route) => {
			const state = new URL(route.request().url()).searchParams.get(
				"state",
			);
			await route.fulfill({
				status: 302,
				headers: {
					location: `${origin}/settings/github?code=fixture-oauth-code&state=${encodeURIComponent(state ?? "")}`,
				},
			});
		},
	);
}

test("registers and authorizes an App from Connections", async ({
	page,
	api,
}) => {
	// The backend E2E owns the one real workspace.git job. This journey proves
	// GitHub browser handoffs through the connection inventory UI.
	// The provider fixture supplies synthetic credentials; only GitHub's browser
	// consent pages are replaced here. Bifrost API calls use live services.
	const settingsResponse = await page.goto("/settings/github");
	expect(settingsResponse?.headers()["cache-control"]).toContain("no-store");
	expect(settingsResponse?.headers()["referrer-policy"]).toBe("no-referrer");
	await mockGitHubConsent(page, "read");
	try {
		await page.getByRole("button", { name: "Add Connection" }).click();
		const setup = page.getByRole("region", { name: "GitHub App Setup" });
		await setup
			.getByLabel("GitHub Owner", { exact: true })
			.fill("thin-git-app");
		await setup
			.getByRole("button", { name: "Create GitHub App", exact: true })
			.click();
		await expect(setup.getByRole("status")).toContainText(
			"Authorization Required",
		);
		expect(page.url()).not.toContain("code=");
		await setup
			.getByRole("button", { name: "Authorize With GitHub" })
			.click();
		const app = page
			.getByRole("group", { name: /Bifrost Fixture App/ })
			.getByRole("button", { name: /1 Saved Account/ });
		await expect(app).toBeVisible();
		await expect(
			page.getByRole("heading", { name: "Workspace Sync", exact: true }),
		).toBeVisible();
		await expect(
			page.getByRole("combobox", { name: "Connection", exact: true }),
		).toContainText("Select a Connection");
		await expect(page.locator("body")).not.toContainText("fixture-secret");
	} finally {
		const latest = await api.get("/api/github/app/setup?purpose=solution");
		if (latest.ok()) {
			const existing = (await latest.json()) as {
				setup_id?: string;
			} | null;
			if (existing?.setup_id)
				await api.delete(`/api/github/app/setup/${existing.setup_id}`);
		}
		const connections = await api.get(
			"/api/github/connections?all_scopes=true",
		);
		if (connections.ok()) {
			const { connections: rows } = (await connections.json()) as {
				connections: Array<{
					id: string;
					app_name?: string;
					organization_id: string | null;
				}>;
			};
			const source = rows.find(
				(row) => row.app_name === "Bifrost Fixture App",
			);
			if (source)
				await api.delete(
					`/api/github/app/solution-sources/${source.id}/credentials?organization_id=${source.organization_id ?? "GLOBAL"}`,
				);
		}
	}
});

test("removes an unfinished App setup from Settings", async ({ page, api }) => {
	const latest = await api.get("/api/github/app/setup");
	const removedCode = "fixture-manifest-code-remove";
	if (latest.ok()) {
		const existing = (await latest.json()) as {
			setup_id?: string;
		} | null;
		if (existing?.setup_id)
			await api.delete(`/api/github/app/setup/${existing.setup_id}`);
	}
	await page.goto("/settings/github");
	const origin = new URL(page.url()).origin;
	await page.route(
		"https://github.com/organizations/*/settings/apps/new?*",
		async (route) => {
			const url = new URL(route.request().url());
			await route.fulfill({
				status: 302,
				headers: {
					location: `${origin}/settings/github?code=${removedCode}&state=${encodeURIComponent(url.searchParams.get("state") ?? "")}`,
				},
			});
		},
	);
	await page.getByRole("button", { name: "Add Connection" }).click();
	const setup = page.getByRole("region", { name: "GitHub App Setup" });
	await setup
		.getByLabel("GitHub Owner", { exact: true })
		.fill("thin-git-app");
	await setup
		.getByRole("button", { name: "Create GitHub App", exact: true })
		.click();
	await expect(setup.getByRole("status")).toContainText(
		"Authorization Required",
	);
	await setup.getByRole("button", { name: "Manage GitHub Access" }).click();
	await setup.getByRole("button", { name: "Remove Connection" }).click();
	await expect(
		page.getByRole("link", { name: "Open App Settings on GitHub" }),
	).toHaveAttribute(
		"href",
		"https://github.com/organizations/thin-git-app/settings/apps/fixture-git-app",
	);
	await page
		.getByRole("alertdialog", { name: "Remove GitHub Connection?" })
		.getByRole("button", { name: "Remove Connection" })
		.click();
	await expect(setup).toHaveCount(0);
	await page.reload();
	await expect(
		page
			.getByRole("region", { name: "GitHub App Setup" })
			.getByRole("status"),
	).toHaveCount(0);
});

test("saves a pending installation without a Workspace binding", async ({
	page,
}) => {
	const account = { id: 2198, account: "northwind" };
	const draft = {
		setup_id: "pending",
		purpose: "workspace",
		stage: "repository",
		app_name: "Northwind Git Sync",
		expires_at: new Date(Date.now() + 1800000).toISOString(),
		installations: [account, { id: 2275, account: "northwind-labs" }],
		repositories: [],
		allow_workspace_write: true,
	};
	let saved = false;
	await page.route("**/api/github/**", async (route) => {
		const request = route.request();
		switch (new URL(request.url()).pathname) {
			case "/api/github/config":
				return route.fulfill({
					json: { configured: false, token_saved: false },
				});
			case "/api/github/app/setup":
			case "/api/github/app/installations":
				return route.fulfill({ json: saved ? null : draft });
			case "/api/github/connections/app":
				expect(request.postDataJSON()).toEqual({
					setup_id: draft.setup_id,
					installation_id: account.id,
					organization_id: expect.any(String),
					name: "northwind",
					allow_workspace_write: false,
				});
				saved = true;
				return route.fulfill({ json: {} });
			case "/api/github/connections/saved/installation":
				expect(request.method()).toBe("GET");
				expect(
					new URL(request.url()).searchParams.get("organization_id"),
				).toBe("GLOBAL");
				return route.fulfill({
					json: {
						url: "https://github.com/organizations/northwind/settings/installations/2198",
					},
				});
			case "/api/github/connections":
				return route.fulfill({
					json: {
						connections: saved
							? [
									{
										id: "saved",
										app_id: 77,
										app_name: draft.app_name,
										organization_id: null,
										name: "northwind",
										installation_account: account.account,
										installation_id: account.id,
										enabled: true,
										auth_kind: "app",
										can_write: false,
										repositories: [],
										solution_bindings: [],
									},
								]
							: [],
						access: saved
							? {
									saved: {
										status: "verified",
										selection: "all",
										contents: "read",
										unavailable_repository_ids: [],
										account: account.account,
									},
								}
							: {},
					},
				});
			default:
				throw new Error(
					"Unexpected GitHub operation during save: " +
						new URL(request.url()).pathname,
				);
		}
	});
	await page.goto("/settings/github");
	await expect(
		page.getByText("northwind-labs", { exact: true }),
	).toBeVisible();
	await page
		.getByRole("button", { name: "Connect northwind", exact: true })
		.click();
	await page
		.getByRole("group", { name: /Northwind Git Sync/ })
		.getByRole("button", { name: /1 Saved Account/ })
		.click();
	await expect(
		page.getByText("No repositories approved in Bifrost"),
	).toBeVisible();
	await expect(page.getByText(/Read Only/)).toBeVisible();
	await expect(page.getByText("No active bindings")).toBeVisible();
	await expect(page.getByText(/Sync is off/)).toBeVisible();
});

test("recovers a legacy replacement callback as a read-only connection", async ({
	page,
	api,
}) => {
	const me = await api.get("/auth/me");
	expect(me.ok()).toBeTruthy();
	const home = (await me.json()).organization_id;
	const accounts = [
		{ id: 22, account: "northwind" },
		{ id: 23, account: "northwind-services" },
		{ id: 24, account: "northwind-labs" },
	];
	const repository = {
		id: 42,
		full_name: "northwind-services/automation",
		private: true,
		default_branch: "main",
	};
	const draft = {
		setup_id: "recovered-legacy-app",
		app_id: 77,
		purpose: "solution",
		source_organization_id: home,
		registration_saved: true,
		recovery: "replace_credentials",
		stage: "repository",
		app_name: "Northwind Git Sync",
		expires_at: new Date(Date.now() + 1_200_000).toISOString(),
		allow_workspace_write: false,
		installations: accounts,
		repositories: [],
	};
	const source = {
		id: "source",
		app_id: 77,
		installation_id: 23,
		installation_account: "northwind-services",
		app_name: draft.app_name,
		name: "northwind-services",
		organization_id: home,
		can_write: false,
		workspace_bound: false,
		enabled: true,
		webhook_enabled: true,
		solution_bindings: [],
		auth_kind: "app",
		repositories: [repository],
	};
	let saved = false;
	await page.route("**/api/github/**", async (route) => {
		const request = route.request();
		switch (new URL(request.url()).pathname) {
			case "/api/github/config":
				return route.fulfill({
					json: { configured: false, token_saved: false },
				});
			case "/api/github/connections":
				return route.fulfill({
					json: {
						connections: saved ? [source] : [],
						access: saved
							? {
									[source.id]: {
										status: "verified",
										selection: "all",
										contents: "read",
										unavailable_repository_ids: [],
										account: source.installation_account,
									},
								}
							: {},
					},
				});
			case "/api/github/app/authorize/complete":
				expect(request.postDataJSON()).toEqual({
					code: "recovered-code",
					state: "oauth.recovered-legacy-app",
				});
				return route.fulfill({ json: draft });
			case "/api/github/app/repositories":
				expect(request.postDataJSON()).toEqual({
					setup_id: draft.setup_id,
					installation_id: 23,
				});
				return route.fulfill({
					json: {
						...draft,
						repositories: [
							repository,
							{
								...repository,
								id: 43,
								full_name: "northwind-services/catalog",
							},
						],
					},
				});
			case "/api/github/app/select":
				expect(request.postDataJSON()).toEqual({
					setup_id: draft.setup_id,
					installation_id: 23,
					repository_id: repository.id,
				});
				saved = true;
				return route.fulfill({
					json: {
						...draft,
						stage: "connected",
						source_id: source.id,
					},
				});
			case "/api/github/app/setup":
				return route.fulfill({ json: null });
			default:
				throw new Error(
					"Unexpected GitHub operation during recovery: " +
						new URL(request.url()).pathname,
				);
		}
	});
	await page.goto(
		"/settings/github?code=recovered-code&state=oauth.recovered-legacy-app",
	);
	await expect(
		page.getByRole("heading", { name: "Workspace Sync", exact: true }),
	).toBeHidden();
	const account = page.getByRole("combobox", {
		name: "GitHub Account",
		exact: true,
	});
	await account.click();
	await page.getByRole("option", { name: "northwind-services" }).click();
	await page
		.getByRole("combobox", { name: "Repository", exact: true })
		.click();
	await page
		.getByRole("option", { name: "northwind-services/automation" })
		.click();
	await page.getByRole("button", { name: "Approve Repository" }).click();
	await expect(
		page.getByRole("combobox", { name: "Connection", exact: true }),
	).toContainText("Select a Connection");
	const app = page
		.getByRole("group", { name: /Northwind Git Sync/ })
		.getByRole("button", { name: /1 Saved Account/ });
	await app.click();
	await expect(
		page.getByText("northwind-services/automation", { exact: true }),
	).toBeVisible();
	await expect(page.getByText(/Read Only/)).toBeVisible();
});

test("reconnects an earlier registered App without re-entering its IDs", async ({
	page,
}) => {
	const attempt = {
		purpose: "solution",
		stage: "repository",
		app_name: "Northwind",
		setup_id: "latest",
		expires_at: "2020-01-01T00:00:00Z",
		recovery: "replace_credentials",
		installations: [],
		repositories: [],
	};
	await page.route("**/api/github/app/setup**", (route) =>
		route.fulfill({
			json:
				new URL(route.request().url()).searchParams.get("purpose") ===
				"solution"
					? {
							...attempt,
							other_setups: [
								{
									...attempt,
									setup_id: "earlier",
									app_name: "Northwind Support",
									registration_saved: true,
									recovery: "reauthorize",
								},
							],
						}
					: null,
		}),
	);
	const destination =
		"https://github.com/login/oauth/authorize?state=oauth.reconnect";
	await page.route("**/api/github/app/authorize", (route) =>
		route.fulfill({ json: { authorization_url: destination } }),
	);
	await page.route(destination, (route) =>
		route.fulfill({ body: "Mock GitHub consent" }),
	);
	await page.goto("/settings/github");
	await expect(page.getByLabel("App ID", { exact: true })).toHaveCount(0);
	await expect(
		page.getByText("Authorization Required", { exact: true }),
	).toBeVisible();
	const request = page.waitForRequest("**/api/github/app/authorize");
	await page.getByRole("button", { name: "Reconnect", exact: true }).click();
	expect((await request).postDataJSON()).toEqual({ setup_id: "earlier" });
	await expect(page).toHaveURL(destination);
});
