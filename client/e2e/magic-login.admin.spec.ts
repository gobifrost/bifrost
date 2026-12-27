import { expect, test } from "./fixtures/api-fixture";

const logo = {
	name: "review-desk.png",
	mimeType: "image/png",
	buffer: Buffer.from(
		"iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAFUlEQVR4nGOUm/D/PwMDAwMTAxQAACgXArDsKm8qAAAAAElFTkSuQmCC",
		"base64",
	),
};

// Test credentials travel through the URL fragment and POST body.
test.use({ trace: "off" });

test("an app-branded sign-in link opens a normal session after Continue", async ({
	api, browser, baseURL, page: settingsPage,
}) => {
	const slug = `review-desk-${crypto.randomUUID()}`;
	const orgs = await api.get("/api/organizations");
	expect(orgs.ok()).toBe(true);
	const [{ id: organizationId }] = await orgs.json();
	const email = `${slug}@example.com`;
	const createUser = await api.post("/api/users", {
		data: { name: "Review Desk Recipient", email, organization_id: organizationId },
	});
	expect(createUser.ok()).toBe(true);
	const { id: userId } = await createUser.json();
	const context = await browser.newContext({ baseURL });
	const settingsPath = "/auth/magic-link/settings";
	const existing = await api.get(settingsPath);
	expect(existing.ok()).toBe(true);
	const { enabled: initiallyEnabled } = await existing.json();
	let appId: string | undefined;
	try {
		await settingsPage.goto("/settings/magic-login-links");
		const switchControl = settingsPage.getByRole("switch", { name: "Enable Magic Login Links" });
		await expect(switchControl).toBeEnabled();
		expect(initiallyEnabled).toBe(false);
		await switchControl.click();
		await expect(switchControl).toBeChecked();
		await settingsPage.reload();
		await expect(switchControl).toBeChecked();

		const createApp = await api.post("/api/applications", {
			data: {
				name: "Review Desk", slug, organization_id: organizationId,
				access_level: "authenticated", app_model: "inline_v1",
			},
		});
		expect(createApp.ok()).toBe(true);
		const app = await createApp.json();
		appId = app.id;
		expect((await api.post(`/api/applications/${appId}/logo`, {
			multipart: { file: logo },
		})).ok()).toBe(true);

		const issue = await api.post(`/api/users/${userId}/magic-login-links`, {
			data: { branding_app_slug: slug, redirect_path: "/apps" },
		});
		expect(issue.status()).toBe(201);
		const { url } = await issue.json();
		const page = await context.newPage();
		await page.goto(url);
		await expect(page.getByRole("heading", { name: "Review Desk" })).toBeVisible();
		const image = page.getByRole("img", { name: "Review Desk" });
		await expect(image).toHaveJSProperty("complete", true);
		expect(await image.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0);
		expect((await context.request.get("/api/auth/me")).status()).toBe(401);

		const refreshed = page.waitForResponse(
			(response) => new URL(response.url()).pathname === "/api/auth/refresh" && response.ok(),
		);
		await page.getByRole("button", { name: "Continue to Review Desk" }).click();
		await expect(page).toHaveURL(/\/apps$/);
		await refreshed;
		const profile = await context.request.get("/api/auth/me");
		expect(profile.ok()).toBe(true);
		expect((await profile.json()).email).toBe(email);

		const issuedUrl = new URL(url);
		const token = new URLSearchParams(issuedUrl.hash.slice(1)).get("token");
		const replay = await context.request.post("/auth/magic-link/redeem", {
			headers: { Origin: issuedUrl.origin },
			data: { token },
		});
		expect(replay.status()).toBe(401);
	} finally {
		await context.close();
		await api.put(settingsPath, { data: { enabled: initiallyEnabled } });
		if (appId) await api.delete(`/api/applications/${appId}`);
		await api.delete(`/api/users/${userId}`);
	}
});
