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

test("registers and authorizes an App for connection review", async ({
	page,
	api,
}) => {
	// The backend E2E owns the one real workspace.git job. This journey proves
	// GitHub browser handoffs through the existing connection-review UI.
	// The provider fixture supplies synthetic credentials; only GitHub's browser
	// consent pages are replaced here. Bifrost API calls use live services.
	const settingsResponse = await page.goto("/settings/github");
	expect(settingsResponse?.headers()["cache-control"]).toContain("no-store");
	expect(settingsResponse?.headers()["referrer-policy"]).toBe("no-referrer");
	await mockGitHubConsent(page, "write");
	try {
		await page
			.getByRole("combobox", { name: "Connection", exact: true })
			.click();
		await page.getByRole("option", { name: /GitHub App/ }).click();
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
		await expect(
			setup.getByText("Authorized", { exact: true }),
		).toBeVisible();
		await setup
			.getByRole("button", { name: "Repositories for thin-git-app" })
			.click();
		await setup
			.getByRole("combobox", { name: "Repository", exact: true })
			.click();
		await page
			.getByRole("option", { name: /thin-git-app\/workspace/ })
			.click();
		await setup
			.getByRole("button", { name: "Use Selected Repository" })
			.click();
		await page
			.getByRole("button", { name: "Review connection", exact: true })
			.click();
		const review = page.getByRole("region", {
			name: "Review workspace connection",
		});
		await expect(review).toContainText("Publish local workspace");
		await expect(page.locator("body")).not.toContainText("fixture-secret");
	} finally {
		const latest = await api.get("/api/github/app/setup");
		if (latest.ok()) {
			const existing = (await latest.json()) as {
				setup_id?: string;
			} | null;
			if (existing?.setup_id)
				await api.delete(`/api/github/app/setup/${existing.setup_id}`);
		}
		await api.post("/api/github/disconnect");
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
	await page
		.getByRole("combobox", { name: "Connection", exact: true })
		.click();
	await page.getByRole("option", { name: /GitHub App/ }).click();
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
		.getByRole("button", { name: /1 Installation/ })
		.click();
	await expect(page.getByText("No repositories approved")).toBeVisible();
	await expect(page.getByText("No active bindings")).toBeVisible();
	await expect(page.getByText(/Sync is off/)).toBeVisible();
});

test("returns from GitHub with an unbound connection in the selected scope", async ({
	page,
	api,
}) => {
	await page.goto("/settings/github");
	await mockGitHubConsent(page, "read");
	// The fixture already has an account. Simulate the moment before the first install.
	await page.route(
		"**/api/github/app/installations",
		async (route) => {
			const response = await route.fetch();
			await route.fulfill({
				response,
				json: { ...(await response.json()), installations: [] },
			});
		},
		{ times: 1 },
	);
	await page.route(
		"https://github.com/apps/fixture-git-app/installations/new?*",
		(route) => {
			const state = new URL(route.request().url()).searchParams.get(
				"state",
			);
			expect(state).toMatch(/^oauth[.]/);
			return route.fulfill({
				status: 302,
				headers: {
					location: new URL(
						"/settings/github?installation_id=2718&code=fixture-oauth-code&state=" +
							encodeURIComponent(state ?? ""),
						page.url(),
					).href,
				},
			});
		},
		{ times: 1 },
	);
	await page.getByRole("button", { name: "Add Connection" }).click();
	await page.locator("#connection-org").click();
	await page.getByRole("option", { name: /^Global/ }).click();
	await page.getByLabel("GitHub Owner", { exact: true }).fill("thin-git-app");
	await page
		.getByRole("button", { name: "Create GitHub App", exact: true })
		.click();
	await page.getByRole("button", { name: "Install & Authorize" }).click();
	const app = page
		.getByRole("group", { name: /Bifrost Fixture App/ })
		.getByRole("button", { name: /1 Installation/ });
	await expect(app).toContainText("1 Installation");
	await expect(app).not.toContainText("Installed on");
	const connections = await api.get(
		"/api/github/connections?all_scopes=true",
	);
	expect(connections.ok()).toBeTruthy();
	const { connections: rows } = await connections.json();
	const source = rows.find(
		(row: { installation_id: number }) => row.installation_id === 2718,
	);
	expect(source).toBeDefined();
	const path = "/api/github/app/solution-sources/" + source.id;
	try {
		expect(source).toMatchObject({
			organization_id: null,
			can_write: false,
			repositories: [],
			workspace_bound: false,
		});
		expect(
			await (await api.get("/api/github/config")).json(),
		).toMatchObject({ configured: false });
		const manage = page.getByRole("button", {
			name: /Manage connection for Bifrost Fixture App/,
		});
		await manage.click();
		await page.route(
			"https://github.com/apps/fixture-git-app/installations/new?*",
			(route) => {
				// Older Apps return an installation hint before issuing a code.
				// The fixture user has no access to the hinted installation.
				const state = new URL(route.request().url()).searchParams.get(
					"state",
				);
				const target = new URL("/settings/github", page.url());
				target.searchParams.set("state", state ?? "");
				target.searchParams.set("installation_id", "9999");
				return route.fulfill({
					status: 302,
					headers: { location: target.href },
				});
			},
		);
		const installRequest = page.waitForRequest(
			"https://github.com/apps/fixture-git-app/installations/new?*",
		);
		const consentRequest = page.waitForRequest(
			"https://github.com/login/oauth/authorize?*",
		);
		await page.getByRole("menuitem", { name: "Add Installation" }).click();
		const initial = new URL((await installRequest).url()).searchParams.get(
			"state",
		);
		const fresh = new URL((await consentRequest).url()).searchParams.get(
			"state",
		);
		expect(fresh).toMatch(/^oauth[.]/);
		expect(fresh).not.toBe(initial);
		await expect(
			page.getByRole("button", { name: "Repositories for thin-git-app" }),
		).toBeVisible();
		await expect(app).toContainText("1 Installation");
		await app.click();
		await page
			.getByRole("button", { name: "Manage access for thin-git-app" })
			.click();
		await expect(
			page.getByRole("menuitem", { name: "Manage on GitHub" }),
		).toBeVisible();
		await expect(
			page.getByRole("menuitem", { name: "Webhook Settings" }),
		).toBeVisible();
		await page
			.getByRole("menuitem", { name: "Authorize Repositories" })
			.click();
		await expect(
			page.getByRole("button", { name: "Repositories for thin-git-app" }),
		).toBeVisible();
	} finally {
		const draft = await (
			await api.get("/api/github/app/setup?purpose=solution")
		).json();
		if (draft?.setup_id)
			await api.delete("/api/github/app/setup/" + draft.setup_id);
		await api.delete(path + "?organization_id=GLOBAL");
		await api.delete(path + "/credentials?organization_id=GLOBAL");
	}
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
