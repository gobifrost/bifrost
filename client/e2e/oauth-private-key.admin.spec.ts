import { execFileSync } from "node:child_process";
import { X509Certificate } from "node:crypto";
import { test, expect } from "./fixtures/api-fixture";

test("an operator configures private key JWT and edits it without retrieving the key", async ({
	page,
	api,
}, testInfo) => {
	const name = "Inventory Service";
	const created = await api.post("/api/integrations", {
		data: { name, authentication_method: "oauth" },
	});
	expect(created.ok()).toBe(true);
	const integration = await created.json();
	const pair = execFileSync(
		"openssl",
		[
			"req",
			"-x509",
			"-newkey",
			"rsa:2048",
			"-nodes",
			"-keyout",
			"-",
			"-subj",
			"/CN=Inventory Service",
			"-days",
			"22",
		],
		{ encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] },
	);
	const boundary = pair.indexOf("-----BEGIN CERTIFICATE-----");
	const privateKey = pair.slice(0, boundary);
	const certificate = pair.slice(boundary);
	try {
		const registration = await fetch(
			"http://scheduler-fixtures:8080/oauth/public-keys",
			{
				method: "POST",
				body: JSON.stringify({
					client_id: "inventory-service",
					public_key: new X509Certificate(
						certificate,
					).publicKey.export({ type: "spki", format: "pem" }),
				}),
			},
		);
		expect(registration.status).toBe(201);
		await page.setViewportSize({ width: 1440, height: 900 });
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
		const authMethod = dialog.getByRole("combobox", {
			name: "Client Authentication",
		});
		await expect(authMethod).toBeVisible();
		await authMethod.click();
		await expect(page.getByRole("option")).toHaveText([
			"Client Secret",
			"Microsoft Entra Certificate",
			"Private Key JWT (Certificate or Key Pair)",
			"Workload JWT",
		]);
		await page
			.getByRole("option", { name: "Microsoft Entra Certificate" })
			.click();
		await dialog
			.getByLabel(/Client ID/)
			.fill("11111111-1111-4111-8111-111111111111");
		await dialog
			.getByLabel(/Directory/)
			.fill("22222222-2222-4222-8222-222222222222");
		await expect(dialog.getByLabel(/Application Object ID/)).toHaveCount(0);
		await dialog
			.getByRole("button", { name: "Generate Certificate" })
			.click();
		await expect(dialog.getByText(/Certificate expires/)).toBeVisible();
		await expect(
			dialog.getByRole("link", { name: "Download Certificate" }),
		).toHaveAttribute("download", "bifrost.cer");
		await expect(
			dialog.getByRole("button", { name: "Verify and Save" }),
		).toBeVisible();
		await testInfo.attach("entra-setup", {
			body: await dialog.screenshot({ animations: "disabled" }),
			contentType: "image/png",
		});
		await dialog
			.getByRole("button", { name: "Help for Directory (Tenant) ID" })
			.hover();
		await expect(page.getByRole("tooltip")).toContainText("token URL");
		await testInfo.attach("entra-help", {
			body: await dialog.screenshot({ animations: "disabled" }),
			contentType: "image/png",
		});
		await dialog.getByRole("button", { name: "Discard Draft" }).click();
		const clip = await dialog.boundingBox();
		await authMethod.click();
		await expect(
			page.getByRole("option", { name: "Workload JWT" }),
		).toBeVisible();
		await testInfo.attach("authentication-choices", {
			body: await page.screenshot({
				clip: clip!,
				animations: "disabled",
			}),
			contentType: "image/png",
		});
		await page
			.getByRole("option", {
				name: "Private Key JWT (Certificate or Key Pair)",
			})
			.click();
		await dialog.getByLabel(/Client ID/).fill("inventory-service");
		await dialog
			.getByLabel("Token URL *", { exact: true })
			.fill("https://fixture-oauth.example.test/private-key/token");
		await dialog
			.getByRole("button", { name: "Generate Certificate" })
			.click();
		await expect(
			dialog.getByRole("link", { name: "Download Certificate" }),
		).toHaveAttribute("download", "bifrost.pem");
		await testInfo.attach("generic-setup", {
			body: await dialog.screenshot({ animations: "disabled" }),
			contentType: "image/png",
		});
		await dialog.getByText("Advanced", { exact: true }).click();
		await testInfo.attach("generic-advanced", {
			body: await dialog.screenshot({ animations: "disabled" }),
			contentType: "image/png",
		});
		for (const name of ["Download Public Key", "Download JWKS"]) {
			const download = page.waitForEvent("download");
			await dialog.getByRole("button", { name }).click();
			const file = await download;
			expect(file.suggestedFilename()).toBe(
				name === "Download JWKS"
					? "bifrost-jwks.json"
					: "bifrost-public.pem",
			);
		}
		await dialog.getByText("Advanced", { exact: true }).click();
		await dialog.getByRole("button", { name: "Discard Draft" }).click();
		await dialog
			.getByRole("button", { name: "Use Existing Certificate" })
			.click();
		await dialog.getByRole("button", { name: "Choose Private Key" }).drop({
			files: {
				name: "service-key.pem",
				mimeType: "application/x-pem-file",
				buffer: Buffer.from(privateKey),
			},
		});
		await expect(
			dialog.getByText("service-key.pem", { exact: true }),
		).toBeVisible();
		await dialog
			.getByRole("button", { name: "Choose Public Certificate" })
			.drop({
				files: {
					name: "service-certificate.cer",
					mimeType: "application/pkix-cert",
					buffer: new X509Certificate(certificate).raw,
				},
			});
		await expect(dialog.getByText(/Certificate expires/)).toBeVisible();
		await dialog
			.getByRole("heading", { name: "Configure OAuth for Integration" })
			.hover();
		await testInfo.attach("private-key-jwt-form", {
			body: await dialog.screenshot({ animations: "disabled" }),
			contentType: "image/png",
		});
		await dialog
			.getByRole("button", { name: "Verify and Save", exact: true })
			.click();
		await expect(dialog).not.toBeVisible();

		const saved = await api.get(
			`/api/oauth/connections/${encodeURIComponent(name)}`,
		);
		expect(saved.ok()).toBe(true);
		const detail = await saved.json();
		expect(detail.token_endpoint_auth_method).toBe("private_key_jwt");
		expect(detail.has_private_key).toBe(true);
		expect(detail.status).toBe("completed");
		expect(detail.private_key).toBeUndefined();
		expect(JSON.stringify(detail)).not.toContain("BEGIN PRIVATE KEY");
		await page
			.getByRole("button", { name: "Default OAuth: Connected" })
			.click();
		await page.getByRole("button", { name: "Edit", exact: true }).click();
		await expect(
			dialog.getByRole("combobox", { name: "Client Authentication" }),
		).toContainText("Private Key JWT");
		await dialog
			.getByRole("button", { name: "Use Existing Certificate" })
			.click();
		const keyZone = dialog.getByRole("button", {
			name: "Replace Private Key",
		});
		const certZone = dialog.getByRole("button", {
			name: "Replace Public Certificate",
		});
		await expect(keyZone).toBeVisible();
		await expect(certZone).toBeVisible();
		// Compare layout pixels before the opening animation scales the dialog.
		const [keyBox, certBox] = await keyZone
			.or(certZone)
			.evaluateAll((zones) =>
				zones.map((zone) => {
					const { offsetTop, offsetWidth, offsetHeight } =
						zone as HTMLElement;
					return { offsetTop, offsetWidth, offsetHeight };
				}),
			);
		expect(certBox).toEqual(keyBox);
		await dialog
			.getByRole("heading", { name: "Edit OAuth Connection" })
			.hover();
		await testInfo.attach("private-key-jwt-edit", {
			body: await dialog.screenshot({ animations: "disabled" }),
			contentType: "image/png",
		});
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
		await certZone.scrollIntoViewIfNeeded();
		await expect(keyZone).toBeInViewport();
		await expect(certZone).toBeInViewport();
		await testInfo.attach("private-key-jwt-mobile-edit", {
			body: await dialog.screenshot({ animations: "disabled" }),
			contentType: "image/png",
		});
		await dialog
			.getByRole("button", { name: "Update Connection", exact: true })
			.click();
		await expect(dialog).not.toBeVisible();
		await expect(
			page.getByRole("button", { name: "Default OAuth: Connected" }),
		).toBeVisible();
	} finally {
		await api.delete(`/api/oauth/connections/${encodeURIComponent(name)}`);
		await api.delete(`/api/integrations/${integration.id}`);
	}
});
