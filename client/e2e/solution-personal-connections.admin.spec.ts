import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import {
	test,
	expect,
	type AuthedApi,
	type BrowserContext,
} from "./fixtures/api-fixture";
import {
	createFreshBrowserContext,
	createChallengeAwareApi,
} from "./fixtures/human-auth";
import { buildSolutionZip } from "./fixtures/solution-zip";

const fixture = "http://scheduler-fixtures:8080";
const issuer = "https://fixture-oauth.example.test/personal";

function app(id: string, slug: string, name: string) {
	return {
		id,
		slug,
		name,
		app_model: "standalone_v2",
		dependencies: {},
		access_level: "authenticated",
		path: "apps/" + slug,
		dist_files: {
			"index.html":
				'<script type="module" src="./assets/index.js"></script>',
			"assets/index.js": `
				(window.__BIFROST_APP_MODULES__ ??= new Map()).set(import.meta.url, {
					mount(el) {
						el.textContent = ${JSON.stringify(name + " ready")};
						return () => el.replaceChildren();
					}
				});`,
		},
	};
}

async function create(api: AuthedApi, path: string, data: object) {
	const response = await api.post(path, { data });
	expect(response.ok(), path + " returned " + response.status()).toBe(true);
	return (await response.json()).id as string;
}

test.describe("Personal connections in a Solution", () => {
	const suffix = randomUUID().slice(0, 8);
	const slug = "planner-" + suffix;
	const profile = "Staff Directory";
	const calendar = "Support Calendar";
	const planner = randomUUID();
	const guide = randomUUID();
	const fields = [
		{
			key: "tenant_id",
			label: "Tenant ID",
			managed: true,
			source_integration: profile,
		},
		{ key: "workspace", label: "Workspace", managed: false },
	];
	const bundle = (version: string) =>
		buildSolutionZip([
			{
				path: "bifrost.solution.yaml",
				content: JSON.stringify({
					slug,
					name: "Support Planner",
					version,
					global_repo_access: false,
				}),
			},
			{
				path: ".bifrost/apps.yaml",
				content: JSON.stringify({
					apps: {
						[planner]: app(planner, slug, "Planner " + version),
						[guide]: app(guide, slug + "-guide", "Guide"),
					},
				}),
			},
			{
				path: ".bifrost/connections.yaml",
				content: JSON.stringify({
					connections: {
						[profile]: {
							kind: "integration",
							app_ids: [planner],
							template: {
								allow_personal_connections: true,
								connection_fields: [],
								oauth: { scopes: ["profile.read"] },
							},
						},
						[calendar]: {
							kind: "mcp_server",
							app_ids: [planner],
							position: 1,
							template: {
								allow_personal_connections: true,
								connection_fields: fields,
								oauth: { scopes: ["fixture.read"] },
							},
						},
					},
				}),
			},
		]);
	const file = {
		name: "planner.zip",
		mimeType: "application/zip",
		buffer: bundle("1.0.0"),
	};
	const cleanups: string[] = [];
	let firstOrg: string;
	let integration: string;

	const sessions: BrowserContext[] = [];

	test.beforeAll(async ({ api, browser }) => {
		const { org1, org2 } = JSON.parse(
			readFileSync("e2e/.auth/credentials.json", "utf8"),
		);
		firstOrg = org1.id;
		integration = await create(api, "/api/integrations", {
			name: profile,
			authentication_method: "oauth",
			allow_personal_connections: true,
		});
		cleanups.push("/api/integrations/" + integration);
		await create(api, "/api/oauth/connections", {
			integration_id: integration,
			oauth_flow_type: "authorization_code",
			authorization_url: issuer + "/authorize",
			token_url: issuer + "/token",
			client_id:
				"http://localhost:3000/api/integrations/" +
				integration +
				"/personal/oauth/client-metadata.json",
			scopes: "profile.read",
			audience: "https://profile.example.test",
		});
		const server = await create(api, "/api/mcp-servers", {
			name: calendar,
			allow_personal_connections: true,
			connection_fields: fields,
			server_url:
				fixture + "/mcp?workspace={workspace}&tenant={tenant_id}",
			oauth_provider: {
				oauth_flow_type: "authorization_code",
				authorization_url: fixture + "/oauth/authorize",
				token_url: fixture + "/oauth/token",
				scopes: ["fixture.read"],
				audience: null,
			},
		});
		cleanups.push("/api/mcp-servers/" + server);
		// Both installs use the same portable IDs. The second organization overrides its mapping.
		for (const org of [org1, org2]) {
			await create(
				api,
				"/api/integrations/" + integration + "/mappings",
				{
					organization_id: org.id,
					entity_id: org === org1 ? "north" : "south",
					entity_name: "Office",
				},
			);
			const connection = await create(api, "/api/mcp-connections", {
				server_id: server,
				organization_id: org.id,
				client_id: "scheduler-fixture-client",
				client_secret: "scheduler-fixture-secret",
				connection_field_overrides:
					org === org1 ? {} : { tenant_id: "alternate" },
				available_in_chat: false,
				available_to_autonomous: false,
			});
			cleanups.push("/api/mcp-connections/" + connection);
			const multipart = { file, organization_id: org.id };
			const preview = async () => {
				const res = await api.post("/api/solutions/install/preview", {
					multipart,
				});
				expect(res.ok(), await res.text()).toBe(true);
				return res.json();
			};
			const plan = await preview();
			expect(plan.existing_install).toBeNull();
			expect(plan.connection_requirements).toEqual(
				expect.arrayContaining([
					expect.objectContaining({
						kind: "integration",
						app_ids: [planner],
						needs_admin_setup: false,
					}),
					expect.objectContaining({
						kind: "mcp_server",
						app_ids: [planner],
						needs_admin_setup: false,
						fields: expect.arrayContaining([
							expect.objectContaining({
								key: "tenant_id",
								source: org === org1 ? "mapping" : "override",
							}),
						]),
					}),
				]),
			);
			// Sign in each user while their installation is running. Neither
			// browser opens the App until both deployments have succeeded.
			await Promise.all([
				installBundle(api, multipart),
				createFreshBrowserContext(
					browser,
					org === org1 ? "org1_user" : "org2_user",
				).then((session) => sessions.push(session)),
			]);
			const upgrade = await preview();
			cleanups.push(
				"/api/solutions/" +
					upgrade.existing_install.id +
					"?confirm=" +
					slug,
			);
			expect(upgrade.connection_requirements).toEqual(
				plan.connection_requirements,
			);
		}
	});

	test.afterAll(async ({ api }) => {
		await Promise.all(sessions.map((session) => session.close()));
		for (const path of cleanups.reverse())
			expect.soft((await api.delete(path)).ok(), path).toBe(true);
	});

	async function installBundle(
		api: AuthedApi,
		multipart: { file: typeof file; organization_id: string },
	) {
		const install = await api.post("/api/solutions/install", {
			multipart,
		});
		expect(install.status(), await install.text()).toBe(202);
		const { deploy_job_id } = await install.json();
		await expect
			.poll(
				async () => {
					const job = await api.get(
						"/api/solutions/deploy-jobs/" + deploy_job_id,
					);
					const body = await job.json();
					if (body.status === "failed") throw new Error(body.error);
					return body.status;
				},
				{ timeout: 30_000 },
			)
			.toBe("succeeded");
	}

	test("the same Solution gates only its dependent App and isolates personal grants by organization", async ({
		api,
	}, testInfo) => {
		const [north, south] = sessions;
		// Only the synthetic issuer's consent page is substituted. Bifrost exchanges the code with the fixture.
		await north.route(issuer + "/authorize?*", async (route) => {
			const query = new URL(route.request().url()).searchParams;
			const result = new URL(query.get("redirect_uri")!);
			result.searchParams.set("code", query.get("code_challenge")!);
			result.searchParams.set("state", query.get("state")!);
			await route.fulfill({
				status: 302,
				headers: { location: result.href },
			});
		});
		const page = await north.newPage();
		const path = "/apps/" + slug;
		const guidePage = await north.newPage();
		await Promise.all([guidePage.goto(path + "-guide"), page.goto(path)]);
		await expect(guidePage.getByText("Guide ready")).toBeVisible();
		await guidePage.close();
		const directory = page.getByRole("group", { name: profile });
		const schedule = page.getByRole("group", { name: calendar });
		await expect(schedule).toBeVisible();
		await expect(directory).toBeVisible();
		if (process.env.PLAYWRIGHT_SCREENSHOT_ALL) {
			await page.screenshot({
				animations: "disabled",
				path: testInfo.outputPath("launch.png"),
			});
		}
		await directory
			.getByRole("button", { name: "Connect", exact: true })
			.click();
		await expect(directory).toHaveCount(0);
		await schedule
			.getByRole("button", { name: "Connect", exact: true })
			.click();
		const setup = page.getByRole("dialog", {
			name: "Connect " + calendar,
		});
		await setup.getByLabel("Workspace").fill("support");
		await expect(setup.getByLabel("Tenant ID")).toHaveCount(0);
		if (process.env.PLAYWRIGHT_SCREENSHOT_ALL) {
			await page.screenshot({
				animations: "disabled",
				path: testInfo.outputPath("workspace.png"),
			});
		}
		await setup
			.getByRole("button", { name: "Continue to Sign In" })
			.click();
		await expect(page.getByText("Planner 1.0.0 ready")).toBeVisible();
		// The second installation must still prompt while the first upgrades.
		const other = await south.newPage();
		await Promise.all([
			installBundle(api, {
				organization_id: firstOrg,
				file: { ...file, buffer: bundle("1.1.0") },
			}),
			other.goto(path),
		]);
		await expect(other.getByRole("group", { name: profile })).toBeVisible();
		await expect(
			other.getByRole("group", { name: calendar }),
		).toBeVisible();
		await page.reload();
		await expect(page.getByText("Planner 1.1.0 ready")).toBeVisible();
		// The standalone Integration journey covers the Disconnect button.
		// Revoke as this user, then verify launch asks for just the missing grant.
		const owner = createChallengeAwareApi(north.request, north);
		const revoked = await owner.delete(
			`/api/integrations/${integration}/personal/oauth`,
		);
		expect(revoked.status()).toBe(204);
		await page.reload();
		await expect(directory).toBeVisible();
		await expect(schedule).toHaveCount(0);
		await directory
			.getByRole("button", { name: "Connect", exact: true })
			.click();
		await expect(page.getByText("Planner 1.1.0 ready")).toBeVisible();
	});
});
