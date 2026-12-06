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
			await settings.setViewportSize({ width: 1440, height: 1000 });
			const addIdentity = settings.getByRole("dialog", {
				name: "Add Workload Identity",
			});
			await expect(addIdentity.getByLabel("Mounted JWT")).toContainText(
				"assertion.jwt",
			);
			const name = "Reporting Integration";
			await addIdentity.getByLabel("Name", { exact: true }).fill(name);
			await addIdentity
				.getByLabel("Client ID")
				.fill("1063470b-76fb-4691-86e5-d6ad870c2c88");
			await addIdentity
				.getByLabel("Scopes")
				.fill(
					"https://reports.example.test/data.read https://reports.example.test/audit.read",
				);
			await addIdentity
				.getByLabel("Token Endpoint")
				.fill("https://fixture-oauth.example.test/oauth/token");
			await testInfo.attach("Workload identity form", {
				body: await addIdentity.screenshot({ animations: "disabled" }),
				contentType: "image/png",
			});
			const formBox = await addIdentity.boundingBox();
			await addIdentity.getByLabel("Connection Type").click();
			const connectionTypes = settings.getByRole("listbox");
			await expect(connectionTypes.getByRole("option")).toHaveCount(2);
			const optionsBox = await connectionTypes.boundingBox();
			expect(formBox).not.toBeNull();
			expect(optionsBox).not.toBeNull();
			if (formBox && optionsBox) {
				const left = Math.floor(Math.min(formBox.x, optionsBox.x));
				const top = Math.floor(Math.min(formBox.y, optionsBox.y));
				await testInfo.attach("Connection type dropdown", {
					body: await settings.screenshot({
						animations: "disabled",
						clip: {
							x: left,
							y: top,
							width:
								Math.ceil(
									Math.max(
										formBox.x + formBox.width,
										optionsBox.x + optionsBox.width,
									),
								) - left,
							height:
								Math.ceil(
									Math.max(
										formBox.y + formBox.height,
										optionsBox.y + optionsBox.height,
									),
								) - top,
						},
					}),
					contentType: "image/png",
				});
			}
			await connectionTypes
				.getByRole("option", { name: "MCP for an Organization" })
				.click();
			await addIdentity
				.getByRole("combobox", { name: "Organization", exact: true })
				.click();
			const organizationSearch = settings.getByRole("combobox", {
				name: "Search organizations",
			});
			await organizationSearch.fill("Bifrost Dev");
			const organizationOption = settings.getByRole("option", {
				name: "Bifrost Dev Org",
			});
			await expect(organizationOption).toBeVisible();
			await expect(
				settings.getByRole("option", { name: "Second Test Org" }),
			).toHaveCount(0);
			const organizationPicker = settings
				.locator('[data-slot="popover-content"]')
				.filter({ has: organizationSearch });
			await testInfo.attach("Searchable organization picker", {
				body: await organizationPicker.screenshot({
					animations: "disabled",
				}),
				contentType: "image/png",
			});
			await organizationOption.click();
			await addIdentity
				.getByLabel("MCP Endpoint")
				.fill("https://inventory.example.test/mcp");
			await addIdentity
				.getByLabel("Name", { exact: true })
				.fill("Inventory MCP");
			await testInfo.attach("MCP connection type", {
				body: await addIdentity.screenshot({ animations: "disabled" }),
				contentType: "image/png",
			});
			await addIdentity
				.getByRole("button", { name: "Add Identity" })
				.click();
			await expect(
				settings.getByText("Inventory MCP", { exact: true }),
			).toBeVisible();
			await expect(addIdentity).toBeHidden();

			await settings
				.getByRole("button", { name: "Add Identity" })
				.click();
			await addIdentity.getByLabel("Name", { exact: true }).fill(name);
			await addIdentity
				.getByLabel("Client ID")
				.fill("fixture-workload-client");
			await addIdentity
				.getByLabel("Scopes")
				.fill("reports.read\nreports.write");
			await addIdentity
				.getByLabel("Token Endpoint")
				.fill("https://fixture-oauth.example.test/oauth/token");
			await addIdentity
				.getByRole("button", { name: "Add Identity" })
				.click();
			await expect(
				settings.getByText(name, { exact: true }),
			).toBeVisible();
			await expect(
				settings.getByText("MCP · Bifrost Dev Org", { exact: true }),
			).toBeVisible();
			await expect(
				settings.getByText("Global Integrations", { exact: true }),
			).toBeVisible();
			const listCard = settings.getByRole("region", {
				name: "Workload Identities",
			});
			await testInfo.attach("Workload identities list", {
				body: await listCard.screenshot({ animations: "disabled" }),
				contentType: "image/png",
			});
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
