import { expect, test } from "./fixtures/api-fixture";

test("verifies and saves a deployment-provided Workload JWT", async ({ api, page }) => {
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
		await page.getByRole("option", { name: "Client Credentials (Service-to-Service)" }).click();
		await editor.getByLabel("Client Authentication").click();
		await page.getByRole("option", { name: "Workload JWT" }).click();
		await editor.getByLabel("Identity Source").click();
		await page.getByRole("option", { name: "Test Workload Identity" }).click();
		await editor.getByRole("button", { name: "Verify and Save" }).click();
		await expect(editor).toBeHidden();
		const result = await api.get(`/api/oauth/connections/${id}`);
		expect(result.status()).toBe(200);
		expect(await result.json()).toMatchObject({
			oauth_flow_type: "client_credentials",
			assertion_source_id: "workload-test",
			client_id: "fixture-workload-client",
			scopes: "reports.read reports.write",
			status: "completed",
		});
	} finally {
		await api.delete(`/api/oauth/connections/${id}`);
		await api.delete(`/api/integrations/${id}`);
	}
});
