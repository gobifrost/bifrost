import { test as base, expect } from "./fixtures/api-fixture";

type Profile = {
	name: string;
	id: string;
	issuer: string;
	callback: string;
	clientId: string;
};

const test = base.extend<{ profile: Profile }>({
	profile: async ({ api }, provide) => {
		const name = "Personal Profile " + crypto.randomUUID().slice(0, 8);
		const created = await api.post("/api/integrations", {
			data: {
				name,
				authentication_method: "oauth",
				allow_personal_connections: true,
			},
		});
		expect(created.status()).toBe(201);
		const { id } = await created.json();
		const base = "http://localhost:3000";
		const issuer = "https://fixture-oauth.example.test";
		const clientId = `${base}/api/integrations/${id}/personal/oauth/client-metadata.json`;
		const callback = `${base}/oauth/personal/${id}`;
		try {
			await provide({ name, id, issuer, clientId, callback });
		} finally {
			expect((await api.delete(`/api/integrations/${id}`)).ok()).toBe(
				true,
			);
		}
	},
});

test("an administrator discovers the public client and publishes its redirect URI", async ({
	profile,
	page,
	context,
}, testInfo) => {
	const { id, issuer, clientId, callback } = profile;
	// The isolated test stack uses localhost. Supply the issuer metadata a public
	// HTTPS deployment would discover, and save it through the real dialog.
	await page.route(
		`**/api/integrations/${id}/personal/oauth/discover`,
		async (route) => {
			expect(route.request().postDataJSON()).toEqual({ issuer });
			await route.fulfill({
				json: {
					client_id: clientId,
					redirect_uri: callback,
					authorization_url: issuer + "/personal/authorize",
					token_url: issuer + "/personal/token",
				},
			});
		},
	);
	await page.goto(`/integrations/${id}`);
	await page
		.getByRole("button", { name: "Default OAuth: Not Set Up" })
		.click();
	await page.getByRole("button", { name: "Set Up OAuth" }).click();
	await expect(
		page.getByRole("switch", { name: "Use Bifrost Client Identity" }),
	).toBeChecked();
	await page.getByLabel("Issuer URL").fill(issuer);
	await page
		.getByRole("button", { name: "Discover Bifrost Client Identity" })
		.click();
	await expect(page.getByLabel(/Authorization URL/)).toHaveValue(
		issuer + "/personal/authorize",
	);
	await page
		.getByLabel("OAuth Resource URL (Optional)")
		.fill("https://profile.example.test");
	await page.getByLabel(/Scopes \(comma/).fill("profile.read");
	await page.getByLabel("Issuer URL").scrollIntoViewIfNeeded();
	if (process.env.PLAYWRIGHT_SCREENSHOT_ALL) {
		await page.screenshot({
			path: testInfo.outputPath("integration-client-settings.png"),
		});
	}
	await page.getByRole("button", { name: "Create Connection" }).click();
	await expect(
		page.getByRole("button", { name: "OAuth: Personal Only" }),
	).toBeVisible();
	const metadata = await context.request.get(clientId);
	expect(await metadata.json()).toMatchObject({
		client_id: clientId,
		redirect_uris: [callback],
		token_endpoint_auth_method: "none",
	});
});

test("a personal Integration handles denied consent, persists sign-in and disconnects", async ({
	profile,
	api,
	page,
	context,
}, testInfo) => {
	const { name, id, issuer, clientId, callback } = profile;
	const configured = await api.post("/api/oauth/connections", {
		data: {
			integration_id: id,
			oauth_flow_type: "authorization_code",
			authorization_url: issuer + "/personal/authorize",
			token_url: issuer + "/personal/token",
			client_id: clientId,
			scopes: "profile.read",
			audience: "https://profile.example.test",
		},
	});
	expect(configured.ok()).toBe(true);
	let denyConsent = true;
	await context.route(issuer + "/personal/authorize?*", async (route) => {
		const query = new URL(route.request().url()).searchParams;
		expect(query.get("client_id")).toBe(clientId);
		expect(query.get("redirect_uri")).toBe(callback);
		expect(query.get("resource")).toBe("https://profile.example.test");
		expect(query.get("code_challenge_method")).toBe("S256");
		expect(query.has("code_verifier")).toBe(false);
		const result = new URL(callback);
		if (denyConsent) {
			result.searchParams.set("error", "access_denied");
			result.searchParams.set(
				"error_description",
				"AADSTS65004: private account details",
			);
		} else {
			result.searchParams.set("code", query.get("code_challenge")!);
		}
		result.searchParams.set("state", query.get("state")!);
		await route.fulfill({
			status: 302,
			headers: { location: result.href },
		});
	});
	await page.goto(`/me/connections/integration/${id}/connect`);
	await expect(page).toHaveURL(
		`/user-settings/connections#connection-integration-${id}`,
	);
	const row = page.getByRole("group", { name, exact: true });
	await expect(row).toContainText("Not Connected");
	await expect(row.getByText("Integration", { exact: true })).toBeVisible();
	await expect(row).toHaveAttribute("aria-current", "true");
	await row.getByRole("button", { name: "Connect", exact: true }).click();
	await expect(row.getByRole("alert")).toContainText("AADSTS65004");
	await expect(row.getByRole("alert")).not.toContainText(
		"private account details",
	);
	denyConsent = false;
	// Hold each actual request until the corresponding progress state is visible.
	let releaseExchange!: () => void;
	let releaseRefresh!: () => void;
	const exchange = new Promise<void>((resolve) => {
		releaseExchange = resolve;
	});
	const refresh = new Promise<void>((resolve) => {
		releaseRefresh = resolve;
	});
	await context.route(
		`**/api/integrations/${id}/personal/oauth/callback`,
		async (route) => {
			await exchange;
			await route.continue();
		},
	);
	try {
		const opened = page.waitForEvent("popup");
		await row.getByRole("button", { name: "Connect", exact: true }).click();
		const popup = await opened;
		await expect(
			popup.getByRole("status").filter({ hasText: "Finishing sign-in" }),
		).toBeVisible();
		if (process.env.PLAYWRIGHT_SCREENSHOT_ALL) {
			await popup.screenshot({
				path: testInfo.outputPath("integration-finishing.png"),
				animations: "disabled",
			});
		}
		await page.route(
			"**/api/integrations/personal-connections",
			async (route) => {
				await refresh;
				await route.continue();
			},
		);
		releaseExchange();
		await expect(row.getByRole("status")).toHaveText(
			"Confirming connection…",
		);
		await expect(row).not.toContainText("Not Connected");
		if (process.env.PLAYWRIGHT_SCREENSHOT_ALL) {
			await page.screenshot({
				path: testInfo.outputPath("integration-confirming.png"),
				animations: "disabled",
			});
		}
	} finally {
		releaseExchange();
		releaseRefresh();
	}
	await expect(row.getByRole("button", { name: "Disconnect" })).toBeVisible();
	await page.reload();
	await expect(row.getByRole("button", { name: "Disconnect" })).toBeVisible();
	if (process.env.PLAYWRIGHT_SCREENSHOT_ALL) {
		await page.screenshot({
			path: testInfo.outputPath("integration-connected.png"),
		});
	}
	await row.getByRole("button", { name: "Disconnect" }).click();
	await expect(row).toContainText("Not Connected");
});
