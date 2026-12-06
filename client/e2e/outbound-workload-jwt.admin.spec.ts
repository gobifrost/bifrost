import type { Locator, Page, TestInfo } from "@playwright/test";
import { expect, test } from "./fixtures/api-fixture";

const settingsPath = "/settings/workload-identities";
const tokenEndpoint = "https://fixture-oauth.example.test/oauth/token";
const clientId = "fixture-workload-client";

async function capture(
	testInfo: TestInfo,
	name: string,
	target: Page | Locator,
) {
	await testInfo.attach(name, {
		body: await target.screenshot({ animations: "disabled" }),
		contentType: "image/png",
	});
}

async function openQuickAdd(page: Page, editor: Locator) {
	const popup = page.waitForEvent("popup");
	await editor.getByRole("link", { name: /Add Workload Identity/ }).click();
	const settings = await popup;
	await settings.setViewportSize({ width: 1440, height: 1200 });
	const form = settings.getByRole("dialog", {
		name: "Add Workload Identity",
	});
	await expect(form.getByLabel("Mounted JWT")).toContainText("assertion.jwt");
	return { settings, form };
}

test("registers a workload JWT from the integration editor and verifies the connection", async ({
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
	const name = "Reporting Integration";
	try {
		await page.goto(`/integrations/${id}`);
		await page.getByRole("button", { name: /Default OAuth/ }).click();
		await page.getByRole("button", { name: "Set Up OAuth" }).click();
		const editor = page.getByRole("dialog");
		await editor.getByLabel("OAuth Flow Type").click();
		await expect(
			page.getByRole("option", { name: "SDK-Managed Workload Identity" }),
		).toBeVisible();
		await capture(
			testInfo,
			"Integration OAuth flow choices",
			page.getByRole("listbox"),
		);
		await page
			.getByRole("option", {
				name: "Client Credentials (Service-to-Service)",
			})
			.click();
		await editor.getByLabel("Token URL").fill(tokenEndpoint);
		await editor.getByLabel(/Scopes/).fill("reports.read, reports.write");
		await editor
			.getByRole("link", { name: /Add Workload Identity/ })
			.scrollIntoViewIfNeeded();
		await capture(testInfo, "Integration Quick Add entry", editor);
		const { settings, form } = await openQuickAdd(page, editor);
		try {
			await expect(form.getByLabel("Allowed Use")).toHaveValue(
				"Global Integrations",
			);
			await form.getByLabel("Name", { exact: true }).fill(name);
			await form.getByLabel("Client ID").fill(clientId);
			await expect(form.getByLabel("Scopes")).toHaveValue(
				"reports.read reports.write",
			);
			await expect(form.getByLabel("Token Endpoint")).toHaveValue(
				tokenEndpoint,
			);
			await capture(testInfo, "Integration Quick Add", form);
			await form.getByRole("button", { name: "Add Identity" }).click();
			await expect(
				settings.getByText(name, { exact: true }),
			).toBeVisible();
		} finally {
			await settings.close();
		}
		await editor.getByLabel("Client Authentication").click();
		await page.getByRole("option", { name: "Workload JWT" }).click();
		await editor.getByLabel("Identity Source").click();
		await page.getByRole("option", { name }).click();
		await capture(testInfo, "Integration identity selected", editor);
		await editor.getByRole("button", { name: "Verify and Save" }).click();
		await expect(editor).toBeHidden();
		const result = await api.get(`/api/oauth/connections/${id}`);
		expect(result.status()).toBe(200);
		expect(await result.json()).toMatchObject({
			oauth_flow_type: "client_credentials",
			assertion_source_id: expect.stringMatching(/^source-/),
			client_id: clientId,
			scopes: "reports.read reports.write",
			status: "completed",
		});
	} finally {
		await api.delete(`/api/oauth/connections/${id}`);
		await api.delete(`/api/integrations/${id}`);
	}
});

test("registers an identity for an MCP URL override and retires it after disconnecting", async ({
	api,
	page,
}, testInfo) => {
	await page.setViewportSize({ width: 1440, height: 1000 });
	const name = "Inventory MCP";
	const resource = "https://inventory.example.test/org/mcp";
	const created = await api.post("/api/mcp-servers", {
		data: {
			name: "Inventory Server",
			server_url: "https://inventory.example.test/default/mcp",
			oauth_provider: {
				oauth_flow_type: "client_credentials",
				token_url: tokenEndpoint,
				scopes: ["reports.read", "reports.write"],
			},
		},
	});
	expect(created.status()).toBe(201);
	const { id } = (await created.json()) as { id: string };
	try {
		await page.goto(`/mcp-servers/${id}`);
		await page.getByRole("button", { name: "New Connection" }).click();
		const editor = page.getByRole("dialog", { name: "New MCP Connection" });
		await editor.getByLabel("Organization").click();
		await page.getByRole("option", { name: "Bifrost Dev Org" }).click();
		await editor.getByLabel("Server URL Override").fill(resource);
		await editor.getByLabel("Client Authentication").click();
		await page.getByRole("option", { name: "Workload JWT" }).click();
		await capture(testInfo, "MCP Quick Add entry", editor);
		const { settings, form } = await openQuickAdd(page, editor);
		try {
			await form.getByLabel("Name", { exact: true }).fill(name);
			await form.getByLabel("Client ID").fill(clientId);
			await expect(form.getByLabel("Token Endpoint")).toHaveValue(
				tokenEndpoint,
			);
			await expect(form.getByLabel("MCP Endpoint")).toHaveValue(resource);
			await capture(testInfo, "MCP Quick Add", form);
			await form.getByRole("button", { name: "Add Identity" }).click();
			await expect(
				settings.getByText(name, { exact: true }),
			).toBeVisible();
		} finally {
			await settings.close();
		}
		await editor.getByLabel("Identity Source").click();
		await page.getByRole("option", { name }).click();
		await editor.getByRole("button", { name: "Verify and Save" }).click();
		await expect(page).toHaveURL(/\/connections\/[^/]+\/edit$/);
		const connectionUrl = page.url();
		const connectionId = new URL(connectionUrl).pathname.split("/").at(-2);
		await expect(
			page.getByText("Verified and active", { exact: false }),
		).toBeVisible();
		await capture(testInfo, "MCP saved connection", page);
		const serviceCard = page.locator('[data-slot="card"]').filter({
			has: page.getByRole("heading", {
				name: "Shared service connection",
			}),
		});
		await capture(testInfo, "MCP saved verification status", serviceCard);

		await page.goto(settingsPath);
		const inventory = page.getByRole("region", {
			name: "Workload Identities",
		});
		await expect(inventory.getByText(name, { exact: true })).toBeVisible();
		await capture(testInfo, "Workload identity inventory", page);
		const dependencyPath = new URL(connectionUrl).pathname;
		await expect(
			inventory
				.getByRole("link")
				.and(page.locator(`a[href="${dependencyPath}"]`)),
		).toBeVisible();
		const card = inventory.getByRole("listitem").filter({ hasText: name });
		await card
			.getByRole("button", { name: "Details", exact: true })
			.click();
		await expect(card.getByText(clientId, { exact: true })).toBeVisible();
		await capture(testInfo, "Registration details", card);
		await inventory.getByRole("button", { name: `Edit ${name}` }).click();
		const edit = page.getByRole("dialog", {
			name: "Edit Workload Identity",
		});
		await expect(edit.getByLabel("Client ID")).toBeDisabled();
		await capture(testInfo, "Edit an in-use identity", edit);
		const renamed = "Inventory Service";
		await edit.getByLabel("Name", { exact: true }).fill(renamed);
		await edit.getByRole("button", { name: "Save Changes" }).click();
		await expect(edit).toBeHidden();
		await expect(
			inventory.getByRole("button", { name: `Remove ${renamed}` }),
		).toBeDisabled();
		const inUse = await api.get(`/api/mcp-connections/${connectionId}`);
		expect(inUse.status()).toBe(200);
		const connection = await inUse.json();
		const sourcePath = `/api/admin/workload-identities/${connection.assertion_source_id}`;
		expect((await api.delete(sourcePath)).status()).toBe(409);

		await page.goto(connectionUrl);
		await page
			.getByRole("button", { name: "Disconnect", exact: true })
			.click();
		await expect(
			page.getByText("Disconnected — setup required", { exact: true }),
		).toBeVisible();
		await capture(testInfo, "MCP disconnected", serviceCard);
		const disconnected = await api.get(
			`/api/mcp-connections/${connectionId}`,
		);
		expect(await disconnected.json()).toMatchObject({
			assertion_source_id: null,
			service_oauth_token_id: null,
		});
		await page.goto(settingsPath);
		await inventory
			.getByRole("button", { name: `Edit ${renamed}` })
			.click();
		await expect(edit.getByLabel("Client ID")).toBeEnabled();
		await capture(testInfo, "Edit an unused identity", edit);
		await edit.getByRole("button", { name: "Cancel" }).click();
		await inventory
			.getByRole("button", { name: `Remove ${renamed}` })
			.click();
		const remove = page.getByRole("alertdialog", {
			name: "Remove Workload Identity?",
		});
		await capture(testInfo, "Remove identity confirmation", remove);
		await remove.getByRole("button", { name: "Remove Identity" }).click();
		await expect(inventory.getByText(renamed, { exact: true })).toHaveCount(
			0,
		);

		await inventory.getByRole("button", { name: "Add Identity" }).click();
		const standalone = page.getByRole("dialog", {
			name: "Add Workload Identity",
		});
		await standalone.getByLabel("Allowed Use").click();
		await capture(
			testInfo,
			"Standalone allowed use choices",
			page.getByRole("listbox"),
		);
		await page
			.getByRole("option", { name: "MCP for an Organization" })
			.click();
		await standalone
			.getByRole("combobox", { name: "Organization", exact: true })
			.click();
		const search = page.getByRole("combobox", {
			name: "Search organizations",
		});
		await search.fill("Bifrost Dev");
		const option = page.getByRole("option", { name: "Bifrost Dev Org" });
		await expect(option).toBeVisible();
		await expect(
			page.getByRole("option", { name: "Second Test Org" }),
		).toHaveCount(0);
		await capture(
			testInfo,
			"Standalone organization search",
			page
				.locator('[data-slot="popover-content"]')
				.filter({ has: search }),
		);
		await option.click();
		await standalone.getByLabel("MCP Endpoint").scrollIntoViewIfNeeded();
		await capture(testInfo, "Standalone registration", standalone);
		await standalone.getByRole("button", { name: "Cancel" }).click();
	} finally {
		await api.delete(`/api/mcp-servers/${id}`);
	}
});
