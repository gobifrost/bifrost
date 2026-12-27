/**
 * MCP Personal Connection Acceptance (Admin)
 *
 * Covers the real user-facing delegated MCP OAuth journey against the local
 * scheduler fixture provider: create server/connection metadata through the
 * API, initiate Connect from the browser UI, complete Bifrost's real MCP OAuth
 * callback, verify the persisted user credential, then disconnect through the
 * UI and prove the credential is removed.
 */

import { readFileSync } from "node:fs";
import type { Page } from "./fixtures/api-fixture";
import { test, expect, type AuthedApi } from "./fixtures/api-fixture";

type MCPServer = { id: string; name: string };
type MCPConnection = { id: string; server_id: string; organization_id: string | null };
type UserMCPCredential = {
	connection_id: string;
	consent_granted_at: string | null;
	granted_scopes?: string[] | null;
};

const SERVER_NAME = "Project Calendar";
const FIXTURE_ORIGIN = "http://scheduler-fixtures:8080";
const FIXTURE_SCOPE = "fixture.read";

async function expectOk(
	response: { ok(): boolean; status(): number },
	method: string,
	path: string,
) {
	expect(
		response.ok(),
		`${method} ${path} returned ${response.status()}`,
	).toBe(true);
}

async function createMcpServer(api: AuthedApi): Promise<MCPServer> {
	const path = "/api/mcp-servers";
	const response = await api.post(path, {
		data: {
			name: SERVER_NAME,
			allow_personal_connections: true,
			server_url: `${FIXTURE_ORIGIN}/mcp?workspace={workspace}`,
			connection_fields: [{ key: "workspace", label: "Workspace", managed: false }],
			oauth_provider: {
				oauth_flow_type: "authorization_code",
				authorization_url: `${FIXTURE_ORIGIN}/oauth/authorize`,
				token_url: `${FIXTURE_ORIGIN}/oauth/token`,
				scopes: [FIXTURE_SCOPE],
				audience: null,
			},
			discovery_metadata: {
				authorization_endpoint: `${FIXTURE_ORIGIN}/oauth/authorize`,
				token_endpoint: `${FIXTURE_ORIGIN}/oauth/token`,
				scopes_supported: [FIXTURE_SCOPE],
				grant_types_supported: ["authorization_code"],
				_source: "scheduler-fixture",
			},
			organization_id: null,
			is_active: true,
		},
	});
	await expectOk(response, "POST", path);
	return (await response.json()) as MCPServer;
}

async function createMcpConnection(
	api: AuthedApi,
	serverId: string,
	organizationId: string | null = null,
): Promise<MCPConnection> {
	const path = "/api/mcp-connections";
	const response = await api.post(path, {
		data: {
			server_id: serverId,
			organization_id: organizationId,
			client_id: organizationId ? "service-client" : "scheduler-fixture-client",
			client_secret: "scheduler-fixture-secret",
			available_in_chat: false,
			available_to_autonomous: false,
		},
	});
	await expectOk(response, "POST", path);
	return (await response.json()) as MCPConnection;
}

async function listUserCredentials(
	api: AuthedApi,
): Promise<UserMCPCredential[]> {
	const path = "/api/me/mcp-connections";
	const response = await api.get(path);
	await expectOk(response, "GET", path);
	return (await response.json()) as UserMCPCredential[];
}

async function expectCredential(
	api: AuthedApi,
	connectionId: string,
	present: boolean,
) {
	await expect
		.poll(
			async () => {
				const credentials = await listUserCredentials(api);
				return credentials.some(
					(credential) => credential.connection_id === connectionId,
				);
			},
			{ message: "personal MCP credential persistence" },
		)
		.toBe(present);
}

async function openConnections(page: Page, connectionId: string) {
	await page.goto(`/me/connections/${connectionId}/connect`);
	await expect(page).toHaveURL(`/user-settings/connections#connection-mcp_server-${connectionId}`);
	await expect(
		page.getByRole("heading", { name: "User Settings" }),
	).toBeVisible({ timeout: 10_000 });
	await expect(
		page.getByRole("region", { name: "Personal Connections" }),
	).toBeVisible({
		timeout: 10_000,
	});
}

function serviceRow(page: Page) {
	return page.getByRole("group", { name: new RegExp(SERVER_NAME) });
}

test.describe("MCP personal connection acceptance", () => {
	let server: MCPServer | undefined;
	let connection: MCPConnection | undefined;
	let organizationConnection: MCPConnection;

	test.beforeAll(async ({ api }) => {
		server = await createMcpServer(api);
		connection = await createMcpConnection(api, server.id);
		expect(connection.organization_id).toBeNull();
		const { org1 } = JSON.parse(readFileSync("e2e/.auth/credentials.json", "utf8"));
		organizationConnection = await createMcpConnection(api, server.id, org1.id);
	});

	test.afterAll(async ({ api }) => {
		if (connection?.id) {
			const response = await api.delete(
				`/api/mcp-connections/${connection.id}`,
			);
			expect(
				[204, 404],
				`DELETE /api/mcp-connections/{connection_id} returned ${response.status()}`,
			).toContain(response.status());
		}
		if (server?.id) {
			const response = await api.delete(`/api/mcp-servers/${server.id}`, {
				params: { hard: true },
			});
			expect(
				[204, 404],
				`DELETE /api/mcp-servers/{server_id} returned ${response.status()}`,
			).toContain(response.status());
		}
	});

	test("connects through MCP OAuth callback and disconnects persisted personal credentials", async ({
		page,
		api,
	}, testInfo) => {
		expect(connection).toBeDefined();
		await expectCredential(api, connection!.id, false);

		const uploaded = await api.post(`/api/mcp-servers/${server!.id}/logo`, {
			multipart: { file: { name:"calendar.svg", mimeType:"image/svg+xml",
				buffer: Buffer.from('<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48"><rect x="4" y="6" width="40" height="38" fill="#3976ce" rx="6"/><path fill="#fff" d="M10 18h28v20H10z"/><path fill="#3976ce" d="M14 22h7v6h-7zM26 22h7v6h-7z"/></svg>') } },
		});
		expect(uploaded.ok()).toBe(true);
		// A scoped Chat link should connect the template exactly once.
		await openConnections(page, organizationConnection.id);
		const returnUrl = page.url();
		const row = serviceRow(page);
		await expect(row).toBeVisible({ timeout: 10_000 });
		await expect(row).toContainText("Not Connected");
		await expect(row.getByRole("combobox")).toHaveCount(0);
		await expect(row.getByText("MCP", { exact: true })).toBeVisible();
		await expect(row).toHaveAttribute("aria-current", "true");
		await expect
			.poll(() => row.locator("img").evaluate((image: HTMLImageElement) => image.naturalWidth))
			.toBeGreaterThan(0);

		await expect(row).not.toContainText("Provider");
		await page.screenshot({
			path: testInfo.outputPath("my-connections.png"),
		});
		const connect = row.getByRole("button", { name: "Connect", exact: true });
		const refresh = page.getByRole("region", { name: "Personal Connections" })
			.getByRole("button", { name: "Refresh", exact: true });
		await expect(refresh).toHaveText("");
		expect((await refresh.boundingBox())!.width).toBeLessThanOrEqual(32);
		async function centeredAction(action: typeof connect) {
			const bounds = (await action.boundingBox())!;
			const card = (await row.boundingBox())!;
			expect(Math.abs(bounds.y + bounds.height / 2 - (card.y + card.height / 2))).toBeLessThanOrEqual(1);
			expect(bounds.x + bounds.width).toBeLessThanOrEqual(card.x + card.width);
			return bounds;
		}
		const before = await centeredAction(connect);
		await expect(row.getByRole("textbox")).toHaveCount(0);
		await connect.click();
		const setup = page.getByRole("dialog", { name: "Connect Project Calendar" });
		await setup.getByLabel("Workspace").fill("northwind");
		await setup.screenshot({ path: testInfo.outputPath("personal-fields.png") });
		const popupPromise = page.waitForEvent("popup");
		await setup.getByRole("button", { name: "Continue to Sign In" }).click();
		const popup = await popupPromise;

		await expectCredential(api, connection!.id, true);
		await expectCredential(api, organizationConnection.id, false);
		if (!popup.isClosed()) await popup.close();
		await expect(row.getByText("Connected", { exact: true })).toBeVisible();

		await expect(page).toHaveURL(returnUrl);
		await page.reload();
		const status = row.getByText("Connected", { exact: true });
		await expect(status).toBeVisible();
		await expect(row).not.toContainText("Provider");
		const heading = row.getByRole("heading", { name: SERVER_NAME });
		expect((await status.boundingBox())!.x).toBe((await heading.boundingBox())!.x);

		await page.screenshot({
			path: testInfo.outputPath("my-connected.png"),
		});
		const disconnect = row.getByRole("button", { name: "Disconnect" });
		await expect(disconnect).toBeVisible();
		expect(await centeredAction(disconnect)).toMatchObject({
			x: before.x,
			width: before.width,
			height: before.height,
		});
		await page.setViewportSize({ width: 390, height: 844 });
		const mobile = await centeredAction(disconnect);
		expect(mobile.width).toBe(before.width);
		const typeBadge = row.getByText("MCP", { exact: true });
		expect((await typeBadge.boundingBox())!.y).toBe((await heading.boundingBox())!.y);
		expect(await row.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
		await page.screenshot({ path: testInfo.outputPath("my-connected-mobile.png") });
		await disconnect.click();
		await expectCredential(api, connection!.id, false);
		await expect(serviceRow(page)).toContainText("Not Connected", {
			timeout: 10_000,
		});
		expect(await centeredAction(connect)).toMatchObject({
			x: mobile.x, width: mobile.width, height: mobile.height,
		});
		await page.screenshot({ path: testInfo.outputPath("my-connections-mobile.png") });
	});
});
