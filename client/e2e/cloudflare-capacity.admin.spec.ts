/**
 * Cloudflare Capacity Settings Happy Path (Admin)
 *
 * The Cloudflare provider never receives a real credential in this test. The
 * API and durable job transports are intercepted so the test still exercises
 * the real Settings flow, including its write-only credential behavior.
 */

import { expect, test } from "./fixtures/api-fixture";
import type { components } from "../src/lib/v1";

const NOW = "2026-11-14T12:00:00Z";
const JOB_ID = "11111111-1111-1111-1111-111111111111";
const NOTIFICATION_ID = "22222222-2222-2222-2222-222222222222";
const FAKE_API_KEY = "cloudflare-test-key-not-a-secret";

type CloudflareCapacityStatus =
	components["schemas"]["CloudflareCapacityStatus"];
type CloudflareCapacityRules = components["schemas"]["CloudflareCapacityRules"];
type CloudflareCapacityConnectAccepted =
	components["schemas"]["CloudflareCapacityConnectAccepted"];
type CloudflareCapacityConnectRequest =
	components["schemas"]["CloudflareCapacityConnectRequest"];
type PlatformJob = components["schemas"]["PlatformJobPublic"];
type Notification = components["schemas"]["NotificationPublic"];
type PoolsListResponse = components["schemas"]["PoolsListResponse"];

const DEFAULT_RULES: CloudflareCapacityRules = {
	workflows: true,
	agents: true,
	app_builds: true,
	other_jobs: true,
	prefer_kubernetes: false,
	workflow_placement: "automatic" as const,
	agent_placement: "automatic" as const,
	app_build_placement: "automatic" as const,
	other_job_placement: "automatic" as const,
};

function cloudflareStatus(
	overrides: Partial<CloudflareCapacityStatus> = {},
): CloudflareCapacityStatus {
	return {
		configured: false,
		active: false,
		oauth_available: false,
		oauth_client_configured: false,
		status: "unconfigured",
		rules: DEFAULT_RULES,
		...overrides,
	};
}

function platformJob(
	status: PlatformJob["status"],
	phase: string,
): PlatformJob {
	return {
		id: JOB_ID,
		job_type: "cloudflare.capacity.apply",
		payload_version: 1,
		resource_type: "worker_capacity",
		resource_id: "cloudflare",
		resource_lock_key: "worker_capacity:cloudflare",
		priority: 100,
		title: "Set up Cloudflare capacity",
		execution_backend: "local",
		requested_by_user_id: "fixture-user",
		requested_by_name: "Fixture Admin",
		status,
		progress: {
			phase,
			current: status === "succeeded" ? 1 : 0,
			total: 1,
			percent: status === "succeeded" ? 100 : 0,
		},
		revision: status === "succeeded" ? 2 : 1,
		attempt: 1,
		max_attempts: 1,
		can_cancel: false,
		created_at: NOW,
		updated_at: NOW,
	};
}

test("an admin connects Cloudflare capacity and saves placement", async ({
	page,
}, testInfo) => {
	await page.setViewportSize({ width: 1280, height: 2050 });
	let sendSocketMessage: ((payload: Record<string, unknown>) => void) | undefined;
	let capacity = cloudflareStatus();
	const credentialRequests: string[] = [];

	page.on("request", (request) => {
		if (request.postData()?.includes(FAKE_API_KEY)) {
			credentialRequests.push(
				`${request.method()} ${new URL(request.url()).pathname}`,
			);
		}
	});

	await page.routeWebSocket(/\/ws\/connect/, (socket) => {
		sendSocketMessage = (payload) => socket.send(JSON.stringify(payload));
		socket.onMessage((raw) => {
			const payload = JSON.parse(String(raw)) as Record<string, unknown>;
			if (payload.type === "subscribe") {
				for (const channel of (payload.channels as string[]) ?? []) {
					sendSocketMessage?.({ type: "subscribed", channel });
				}
			}
			if (payload.type === "ping") {
				socket.send(JSON.stringify({ type: "pong" }));
			}
		});
	});

	let workers: PoolsListResponse = {
		pools: [],
		total: 0,
		capacity_overview: {
			global_managed_limit: 10,
			managed_in_use: 0,
			cloudflare_profile_limit: null,
			cleanup_pending_count: 0,
			forms: [],
		},
	};
	await page.route("**/api/platform/workers**", async (route) => {
		await route.fulfill({ json: workers });
	});

	await page.route("**/api/admin/worker-capacity/cloudflare", async (route) => {
		if (route.request().method() === "GET") {
			await route.fulfill({ json: capacity });
			return;
		}
		if (route.request().method() === "POST") {
			const request = route.request().postDataJSON() as CloudflareCapacityConnectRequest;
			expect(request).toEqual({
				api_key: FAKE_API_KEY,
				max_workers: 2,
			});
			const connection = cloudflareStatus({
				configured: true,
				status: "provisioning",
				last_job_id: JOB_ID,
				max_workers: 2,
			});
			const accepted: CloudflareCapacityConnectAccepted = {
				job_id: JOB_ID,
				connection,
			};
			await route.fulfill({ status: 202, json: accepted });
			return;
		}
		await route.fallback();
	});

	await page.route("**/api/platform-jobs/11111111-1111-1111-1111-111111111111", async (route) => {
		await route.fulfill({ json: platformJob("running", "Preparing Cloudflare") });
	});

	await page.route("**/api/admin/worker-capacity/cloudflare/rules", async (route) => {
		expect(route.request().method()).toBe("PUT");
		const rules = route.request().postDataJSON() as CloudflareCapacityRules;
		expect(rules).toEqual({
			...DEFAULT_RULES,
			workflow_placement: "require_kubernetes",
			app_build_placement: "require_cloudflare",
		});
		capacity = cloudflareStatus({
			configured: true,
			active: true,
			status: "ready",
			endpoint: "https://workers.cloudflare.com",
			scope: "account",
			worker_version: "2026.11.14",
			max_workers: 2,
			memory_limit_bytes: 4 * 1024 ** 3,
			rules,
		});
		await route.fulfill({ json: capacity });
	});

	await page.goto("/settings/ai");
	await page.getByRole("button", { name: "Workers", exact: true }).click();
	await page
		.getByRole("button", { name: "Scaling & Isolation", exact: true })
		.click();

	await expect(page.getByRole("region", { name: "Job Placement" })).toBeVisible();
	const providers = page.getByRole("region", { name: "Providers", exact: true });
	await expect(providers.getByText("$27.75–$54.03 / month")).toBeVisible();
	const apiKey = providers.getByLabel("Cloudflare API Token");
	await expect(apiKey).toBeVisible();
	await apiKey.fill(FAKE_API_KEY);

	const [connected] = await Promise.all([
		page.waitForResponse(
			(response) =>
				response.url().endsWith("/api/admin/worker-capacity/cloudflare") &&
				response.request().method() === "POST",
		),
		page.getByRole("button", { name: "Connect Cloudflare", exact: true }).click(),
	]);
	expect(connected.status()).toBe(202);
	expect(credentialRequests).toEqual([
		"POST /api/admin/worker-capacity/cloudflare",
	]);
	await expect(apiKey).toBeHidden();
	await expect(page.getByText("Setup In Progress", { exact: true })).toBeVisible();

	capacity = cloudflareStatus({
		configured: true,
		active: true,
		status: "ready",
		endpoint: "https://workers.cloudflare.com",
		scope: "account",
		worker_version: "2026.11.14",
		max_workers: 2,
		memory_limit_bytes: 4 * 1024 ** 3,
		rules: DEFAULT_RULES,
	});
	if (!sendSocketMessage) {
		throw new Error("Cloudflare setup websocket did not connect");
	}
	const notification: Notification = {
		id: NOTIFICATION_ID,
		category: "system",
		title: "Cloudflare capacity ready",
		description: "Cloudflare setup completed.",
		status: "succeeded",
		percent: 100,
		error: null,
		result: null,
		metadata: { job_id: JOB_ID },
		created_at: NOW,
		updated_at: NOW,
		user_id: "fixture-user",
	};
	sendSocketMessage({ type: "notification_updated", notification });
	sendSocketMessage({
		type: "platform_job_updated",
		job: platformJob("succeeded", "Cloudflare setup completed"),
	});

	await expect(page.getByText("Provider Ready", { exact: true })).toBeVisible();
	await expect(page.getByLabel("Replace Cloudflare API Token")).toHaveValue("");
	await expect(
		page.getByText("Cloudflare verified the connection."),
	).toBeVisible();
	await expect(page.getByText("4 GiB per worker (fixed)")).toBeVisible();
	await expect(page.getByText("2026.11.14", { exact: true })).toBeVisible();
	await providers.screenshot({ path: testInfo.outputPath("cloudflare-ready.png") });

	// Docker Compose workers register as deployment workers.
	workers = {
		...workers,
		capacity_overview: {
			global_managed_limit: 10, managed_in_use: 2, cloudflare_profile_limit: 2,
			cleanup_pending_count: 0,
			forms: [
				{ form: "static", active: 2, ready: 2, starting: 0, draining: 0, reserved: 0 },
				{ form: "external", active: 2, ready: 1, starting: 1, draining: 0, reserved: 0 },
			],
		},
	};
	await page.getByRole("button", { name: "Refresh Capacity Overview" }).click();
	const overview = page.locator("#worker-capacity");
	await expect(overview.getByText("Ready 2 · Starting 0")).toBeVisible();
	await expect(overview.getByText("Ready 1 · Starting 1")).toBeVisible();
	await overview.screenshot({ path: testInfo.outputPath("docker-plus-cloudflare.png") });


	await page.getByRole("combobox", { name: "Workflows and Services Placement" }).click();
	await page.getByRole("option", { name: "Kubernetes", exact: true }).click();
	await page.getByRole("combobox", { name: "Compatible App Builds Placement" }).click();
	await page.getByRole("option", { name: "Cloudflare", exact: true }).click();
	const agents = page.getByRole("combobox", { name: "Agents and Summaries Placement" });
	const otherJobs = page.getByRole("combobox", { name: "Other Compatible Jobs Placement" });
	const [savedRules] = await Promise.all([
		page.waitForResponse(
			(response) =>
				response.url().endsWith("/api/admin/worker-capacity/cloudflare/rules") &&
				response.request().method() === "PUT",
		),
		page.getByRole("button", { name: "Save Job Placement", exact: true }).click(),
	]);
	expect(savedRules.ok(), await savedRules.text()).toBeTruthy();
	await expect(agents).toHaveText("Automatic");
	await expect(otherJobs).toHaveText("Automatic");
	expect(savedRules.request().postDataJSON()).toMatchObject({
		workflow_placement: "require_kubernetes",
		app_build_placement: "require_cloudflare",
	});
	await page.getByRole("region", { name: "Job Placement" }).screenshot({ path: testInfo.outputPath("cloudflare-placement.png") });

	await page.setViewportSize({ width: 390, height: 844 });
	await expect(page.getByText("Cloudflare Workers", { exact: true })).toBeVisible();
	expect(
		await page.evaluate(
			() => document.documentElement.scrollWidth <= window.innerWidth,
		),
	).toBe(true);
	await page.setViewportSize({ width: 390, height: 1900 });
	await providers.screenshot({ path: testInfo.outputPath("cloudflare-capacity-mobile.png") });

	await page.setViewportSize({ width: 1280, height: 2050 });
	capacity = {
		...capacity,
		status: "failed",
		error: "Cloudflare registry credentials were unavailable",
	};
	await providers.getByRole("button", { name: "Reload Status" }).click();
	await expect(providers.getByText("Setup Needs Attention")).toBeVisible();
	await expect(providers.getByRole("button", { name: "Retry Setup" })).toBeEnabled();
	await providers.screenshot({ path: testInfo.outputPath("cloudflare-setup-failure.png") });
});

test("an admin chooses Cloudflare OAuth and returns from sign-in", async ({ page }, testInfo) => {
	await page.setViewportSize({ width: 1280, height: 1550 });
	const code = "cloudflare-code-fixture";
	const state = "cloudflare-state-fixture";
	let submissions = 0;
	let denied = true;
	const redirect = "https://example.bifrost.dev/settings/kubernetes-executions";
	const credentials = { client_id: "fixture-client-id", client_secret: "fixture-client-secret" };
	let capacity = cloudflareStatus({ oauth_available: true, oauth_redirect_uri: redirect });

	await page.route("**/api/admin/worker-capacity/cloudflare", async (route) => {
		if (route.request().method() === "GET") {
			await route.fulfill({ json: capacity });
			return;
		}
		expect(route.request().postDataJSON()).toEqual({ oauth_code: code, oauth_state: state });
		submissions++;
		capacity = cloudflareStatus({
			configured: true, oauth_available: true, oauth_client_configured: true,
			status: "provisioning", last_job_id: JOB_ID,
		});
		await route.fulfill({ status: 202, json: { job_id: JOB_ID, connection: capacity } });
	});

	await page.route(`**/api/platform-jobs/${JOB_ID}`, async (route) => {
		await route.fulfill({ json: platformJob("running", "Preparing Cloudflare") });
	});

	await page.route("**/api/admin/worker-capacity/cloudflare/oauth/authorize?*", async (route) => {
		const requestUrl = new URL(route.request().url());
		expect(requestUrl.searchParams.get("max_workers")).toBe("2");
		expect(route.request().postDataJSON()).toEqual(credentials);
		expect(route.request().url()).not.toContain(credentials.client_secret);
		// Simulate Cloudflare returning to the registered installation callback.
		const callback = new URL("/settings/kubernetes-executions", requestUrl.origin);
		callback.search = new URLSearchParams(denied ? { error: "access_denied", state } : { code, state }).toString();
		await route.fulfill({ json: { authorization_url: callback.toString() } });
	});

	await page.goto("/settings/kubernetes-executions");
	const oauth = page.getByRole("radio", { name: "OAuth" });
	const apiTokenMethod = page.getByRole("radio", { name: "API Token", exact: true });
	const token = page.getByLabel("Cloudflare API Token", { exact: true });
	const signIn = page.getByRole("button", { name: "Sign In With Cloudflare" });
	await expect(oauth).toBeChecked();
	await expect(token).toBeHidden();
	const providers = page.getByRole("region", { name: "Providers", exact: true });
	const clientId = providers.getByLabel("Client ID", { exact: true });
	const clientSecret = providers.getByLabel("Client Secret", { exact: true });
	await expect(providers.getByRole("link", { name: /Setup Guide/ })).toHaveAttribute("target", "_blank");
	await expect(providers.getByLabel("Callback URL")).toHaveValue(redirect);
	await expect(clientSecret).toHaveAttribute("type", "password");
	await expect(signIn).toBeDisabled();
	await providers.screenshot({ path: testInfo.outputPath("cloudflare-oauth.png") });
	await apiTokenMethod.click();
	await expect(signIn).toBeHidden();
	await providers.screenshot({ path: testInfo.outputPath("cloudflare-api-token.png") });
	await token.fill("unsubmitted-token");
	await oauth.click();
	await apiTokenMethod.click();
	await expect(token).toHaveValue("");
	await oauth.click();
	await clientId.fill(credentials.client_id);
	await clientSecret.fill(credentials.client_secret);
	await signIn.click();
	await expect(providers.getByRole("alert")).toHaveText(/Cloudflare sign-in was not completed/);
	expect(submissions).toBe(0);
	await expect(clientSecret).toHaveValue("");
	await providers.screenshot({ path: testInfo.outputPath("cloudflare-auth-failure.png") });

	denied = false;
	await clientId.fill(credentials.client_id);
	await clientSecret.fill(credentials.client_secret);
	await signIn.click();
	await expect(page.getByText("Setup In Progress", { exact: true })).toBeVisible();
	await providers.screenshot({ path: testInfo.outputPath("cloudflare-provisioning.png") });
	expect(submissions).toBe(1);
	await expect(page).toHaveURL(/\/settings\/kubernetes-executions$/);

	capacity = {
		...capacity,
		active: true,
		status: "ready",
		last_job_id: null,
		worker_version: "2026.11.14",
		memory_limit_bytes: 4 * 1024 ** 3,
	};
	await page.reload();
	await expect(providers.getByText("Provider Ready")).toBeVisible();
	await expect(clientSecret).toHaveValue("");
	await expect(signIn).toBeEnabled();
	await providers.screenshot({ path: testInfo.outputPath("cloudflare-oauth-replacement.png") });
});
