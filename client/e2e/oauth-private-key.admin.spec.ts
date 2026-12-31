import { generateKeyPairSync } from "node:crypto";
import { test, expect } from "./fixtures/api-fixture";

test("an operator configures private key JWT and edits it without retrieving the key", async ({
	page,
	api,
}, testInfo) => {
	const name = `Private Key JWT ${Date.now()}`;
	const created = await api.post("/api/integrations", {
		data: { name, authentication_method: "oauth" },
	});
	expect(created.ok()).toBe(true);
	const integration = await created.json();
	const { privateKey } = generateKeyPairSync("rsa", {
		modulusLength: 2048,
		privateKeyEncoding: { type: "pkcs8", format: "pem" },
		publicKeyEncoding: { type: "spki", format: "pem" },
	});
	try {
		await page.goto(`/integrations/${integration.id}`);
		await page.getByRole("button", { name: /Default OAuth:/ }).click();
		await page
			.getByRole("button", { name: "Set Up OAuth", exact: true })
			.click();
		const dialog = page.getByRole("dialog");
		await dialog.getByRole("combobox", { name: /OAuth Flow Type/ }).click();
		await page
			.getByRole("option", {
				name: "Client Credentials (Service-to-Service)",
			})
			.click();
		await dialog
			.getByRole("combobox", { name: "Client Authentication" })
			.click();
		await page
			.getByRole("option", {
				name: "Private Key JWT (Certificate or Key Pair)",
			})
			.click();
		await dialog.getByLabel(/Client ID/).fill("generic-service-client");
		await dialog
			.getByLabel("Private Key *", { exact: true })
			.setInputFiles({
				name: "service-key.pem",
				mimeType: "application/x-pem-file",
				buffer: Buffer.from(privateKey),
			});
		await expect(
			dialog.getByText("service-key.pem", { exact: true }),
		).toBeVisible();
		await dialog
			.getByLabel("Key ID", { exact: true })
			.fill("registered-public-key");
		await dialog
			.getByLabel("Assertion Audience", { exact: true })
			.fill("https://issuer.example/");
		await dialog
			.getByLabel("Token URL *", { exact: true })
			.fill("https://issuer.example/token");
		await testInfo.attach("private-key-jwt-form", {
			body: await dialog.screenshot(),
			contentType: "image/png",
		});
		await dialog
			.getByRole("button", { name: "Create Connection", exact: true })
			.click();
		await expect(dialog).not.toBeVisible();

		const saved = await api.get(
			`/api/oauth/connections/${encodeURIComponent(name)}`,
		);
		expect(saved.ok()).toBe(true);
		const detail = await saved.json();
		expect(detail.token_endpoint_auth_method).toBe("private_key_jwt");
		expect(detail.has_private_key).toBe(true);
		expect(detail.private_key).toBeUndefined();
		expect(JSON.stringify(detail)).not.toContain("BEGIN PRIVATE KEY");
		await page.getByRole("button", { name: /Default OAuth:/ }).click();
		await page.getByRole("button", { name: "Edit", exact: true }).click();
		await expect(
			dialog.getByRole("combobox", { name: "Client Authentication" }),
		).toContainText("Private Key JWT");
		await expect(
			dialog.getByText(/A credential is already configured/),
		).toBeVisible();
		await page.setViewportSize({ width: 390, height: 844 });
		await expect(
			dialog.getByRole("button", {
				name: "Update Connection",
				exact: true,
			}),
		).toBeInViewport();
		expect(
			await page.evaluate(
				() => document.documentElement.scrollWidth <= window.innerWidth,
			),
		).toBe(true);
		await testInfo.attach("private-key-jwt-mobile-edit", {
			body: await dialog.screenshot(),
			contentType: "image/png",
		});
		await dialog
			.getByRole("button", { name: "Update Connection", exact: true })
			.click();
		await expect(dialog).not.toBeVisible();
	} finally {
		await api.delete(`/api/oauth/connections/${encodeURIComponent(name)}`);
		await api.delete(`/api/integrations/${integration.id}`);
	}
});
