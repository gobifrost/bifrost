import { expect, test } from "./fixtures/api-fixture";

const atlassianScopes = [
	"read:jira-work",
	...Array.from({ length: 41 }, (_, index) => `atlassian:scope:${index + 1}`),
];

test("an administrator configures personal connection fields and MCP branding", async ({
	page,
	api,
}, testInfo) => {
	const name = "Team Calendar";
	let serverId: string | undefined;

	try {
		await page.route("**/api/mcp-servers/discover", async (route) => {
			await route.fulfill({
				json: {
					metadata: {
						authorization_server_metadata: {
							issuer: "https://auth.atlassian.example.test",
							authorization_endpoint:
								"https://auth.atlassian.example.test/authorize",
							token_endpoint:
								"https://auth.atlassian.example.test/token",
							scopes_supported: atlassianScopes,
							client_id_metadata_document_supported: true,
						},
						protected_resource_metadata: {
							resource:
								"https://mcp.atlassian.example.test/v2/mcp",
						},
					},
				},
			});
		});
		await page.goto("/mcp-servers");
		await page
			.getByRole("button", { name: "New Server", exact: true })
			.first()
			.click();
		const dialog = page.getByRole("dialog", { name: "New MCP Server" });
		await dialog.getByLabel("Display name").fill(name);
		await dialog
			.getByLabel("Server URL")
			.fill("https://calendar.example.test/tenants/{tenant_id}/mcp");
		await dialog
			.getByRole("button", { name: "Discover OAuth metadata" })
			.click();
		await expect(
			dialog.getByRole("heading", {
				name: "Requested OAuth Permissions",
			}),
		).toBeVisible();
		await expect(
			dialog.getByText(/42 provider permissions available/),
		).toBeVisible();
		await dialog
			.getByLabel("Filter provider permissions")
			.fill("read:jira-work");
		const requestedScope = dialog.getByRole("checkbox", {
			name: "Request scope read:jira-work",
		});
		await expect(requestedScope).not.toBeChecked();
		await requestedScope.check();
		await expect(requestedScope).toBeChecked();
		const checkbox = await requestedScope.boundingBox();
		expect(checkbox).not.toBeNull();
		expect(checkbox!.height).toEqual(checkbox!.width);
		await dialog
			.getByRole("heading", { name: "Requested OAuth Permissions" })
			.scrollIntoViewIfNeeded();
		await page.screenshot({
			path: testInfo.outputPath("requested-oauth-permissions.png"),
		});
		await dialog.getByLabel("Allow Personal Connections").click();
		await dialog
			.getByRole("button", { name: "Add Connection Field" })
			.click();
		const fieldKey = dialog.getByLabel("Connection field key 1");
		await fieldKey.pressSequentially("tenant_id");
		await expect(fieldKey).toHaveValue("tenant_id");
		await expect(fieldKey).toBeFocused();
		await dialog.getByLabel("Connection field label 1").fill("Tenant ID");
		const createRequest = page.waitForRequest(
			(request) =>
				request.method() === "POST" &&
				new URL(request.url()).pathname === "/api/mcp-servers",
		);
		await dialog.getByRole("button", { name: "Create Server" }).click();
		const createBody = (await createRequest).postDataJSON() as {
			oauth_provider?: { scopes?: string[] };
		};
		expect(createBody.oauth_provider?.scopes).toEqual(["read:jira-work"]);

		await expect(page).toHaveURL(/\/mcp-servers\/[^/]+$/);
		serverId = new URL(page.url()).pathname.split("/").pop();
		expect(serverId).toBeTruthy();

		await page.getByRole("tab", { name: "Server settings" }).click();
		await expect(
			page.getByRole("heading", { name: "Connection Fields" }),
		).toBeVisible();
		await expect(
			page.getByLabel("Allow Personal Connections"),
		).toBeChecked();
		await expect(page.getByLabel("Connection field key 1")).toHaveValue(
			"tenant_id",
		);

		await expect(
			page.getByText("MCP server created", { exact: true }),
		).toBeHidden();
		await page.setViewportSize({ width: 1440, height: 1220 });
		await page
			.getByRole("button", { name: "Save Connection Settings" })
			.scrollIntoViewIfNeeded();
		await page.screenshot({
			path: testInfo.outputPath(
				"personal-connections-server-settings.png",
			),
			fullPage: false,
		});
		await page.setViewportSize({ width: 390, height: 1100 });
		await page
			.getByRole("button", { name: "Save Connection Settings" })
			.scrollIntoViewIfNeeded();
		await page.screenshot({
			path: testInfo.outputPath(
				"personal-connections-server-settings-mobile.png",
			),
			fullPage: false,
		});
		await page.setViewportSize({ width: 1440, height: 1220 });

		const logoUpload = page.getByRole("group", {
			name: "Upload MCP server logo",
		});
		await logoUpload.locator('input[type="file"]').setInputFiles({
			name: "personal-mcp-logo.svg",
			mimeType: "image/svg+xml",
			buffer: Buffer.from(
				'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" fill="#2fd4d4"/></svg>',
			),
		});
		await expect(
			page.getByText("Image updated", { exact: true }),
		).toBeVisible();

		const response = await api.get(`/api/mcp-servers/${serverId}`);
		expect(response.ok(), await response.text()).toBe(true);
		expect(await response.json()).toMatchObject({
			allow_personal_connections: true,
			connection_fields: [
				{
					key: "tenant_id",
					label: "Tenant ID",
					managed: true,
				},
			],
		});
	} finally {
		if (serverId) {
			const response = await api.delete(`/api/mcp-servers/${serverId}`, {
				params: { hard: true },
			});
			expect([204, 404]).toContain(response.status());
		}
	}
});
