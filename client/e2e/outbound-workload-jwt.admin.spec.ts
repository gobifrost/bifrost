import { expect, test } from "./fixtures/api-fixture";

test("registers a mounted identity from the connection editor and verifies the connection", async ({
	api,
	page,
}, testInfo) => {
	const created = await api.post("/api/integrations", {
		data: {
			name: `Outbound Workload JWT ${Date.now()}`,
			authentication_method: "oauth",
		},
	});
	expect(created.status()).toBe(201);
	const { id } = (await created.json()) as { id: string };

	try {
		await page.goto(`/integrations/${id}`);
		await page.getByRole("button", { name: /Default OAuth/ }).click();
		await page.getByRole("button", { name: "Set Up OAuth" }).click();
		const editor = page.getByRole("dialog");
		await editor.getByLabel("OAuth Flow Type", { exact: false }).click();
		await page
			.getByRole("option", {
				name: "Client Credentials (Service-to-Service)",
			})
			.click();
		const openedSettings = page.waitForEvent("popup");
		await editor
			.getByRole("link", { name: /Add Workload Identity/ })
			.click();
		const settings = await openedSettings;
		try {
			const addIdentity = settings.getByRole("dialog", {
				name: "Add Workload Identity",
			});
			await expect(addIdentity.getByLabel("Mounted JWT")).toContainText(
				"assertion.jwt",
			);
			const name = `Test Workload Identity ${Date.now()}`;
			await addIdentity.getByLabel("Name", { exact: true }).fill(name);
			await addIdentity
				.getByLabel("Client ID")
				.fill("fixture-workload-client");
			await addIdentity
				.getByLabel("Scopes")
				.fill("reports.read reports.write");
			await addIdentity
				.getByLabel("Token Endpoint")
				.fill("https://fixture-oauth.example.test/oauth/token");
			await testInfo.attach("Workload identity setup", {
				body: await settings.screenshot(),
				contentType: "image/png",
			});
			await addIdentity
				.getByRole("button", { name: "Add Identity" })
				.click();
			await expect(
				settings.getByText(name, { exact: true }),
			).toBeVisible();
			await settings.close();
			await page.bringToFront();
			await editor.getByLabel("Client Authentication").click();
			await page.getByRole("option", { name: "Workload JWT" }).click();
			await editor.getByLabel("Identity Source").click();
			await page.getByRole("option", { name }).click();
		} finally {
			if (!settings.isClosed()) await settings.close();
		}
		await editor.getByRole("button", { name: "Verify and Save" }).click();
		await expect(editor).toBeHidden();
		const result = await api.get(`/api/oauth/connections/${id}`);
		expect(result.status()).toBe(200);
		expect(await result.json()).toMatchObject({
			oauth_flow_type: "client_credentials",
			assertion_source_id: expect.stringMatching(/^source-/),
			client_id: "fixture-workload-client",
			scopes: "reports.read reports.write",
			status: "completed",
		});
	} finally {
		await api.delete(`/api/oauth/connections/${id}`);
		await api.delete(`/api/integrations/${id}`);
	}
});
