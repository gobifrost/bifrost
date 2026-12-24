import { test, expect } from "./fixtures/api-fixture";

type GitHubConfig = {
	configured: boolean;
	token_saved: boolean;
	repo_url: string | null;
	branch: string | null;
	backup_path: string | null;
};

const REPO = "fixture-owner/settings-acceptance";
const BRANCH = "release/settings-acceptance";

function unconfiguredConfig(): GitHubConfig {
	return {
		configured: false,
		token_saved: false,
		repo_url: null,
		branch: null,
		backup_path: null,
	};
}

test.describe("GitHub settings acceptance (admin)", () => {
	test("reviews a selected repository and queues an explicit reconciliation", async ({
		page,
		api,
	}) => {
		await page.addInitScript(() => localStorage.setItem("theme", "light"));
		const config = unconfiguredConfig();
		const me = await api.get("/auth/me");
		expect(me.ok()).toBeTruthy();
		const home = (await me.json()).organization_id;
		await page.route("**/api/github/app/setup**", (route) =>
			route.fulfill({ json: null }),
		);
		let previewPayload: unknown;
		let connectPayload: unknown;
		const repository = {
			id: 7,
			full_name: REPO,
			default_branch: "main",
			private: true,
		};
		const connection = {
			id: "engineering",
			app_id: 42,
			app_name: "Engineering App",
			name: "Engineering",
			installation_id: 23,
			installation_account: "engineering",
			organization_id: home,
			enabled: true,
			can_write: true,
			workspace_bound: false,
			auth_kind: "app",
			solution_bindings: [],
			repositories: [repository],
		};
		await page.route("**/api/github/connections**", (route) =>
			route.fulfill({
				json: {
					connections: [connection],
					access: {
						[connection.id]: {
							status: "verified",
							selection: "all",
							contents: "write",
							unavailable_repository_ids: [],
							account: connection.installation_account,
						},
					},
				},
			}),
		);

		await page.route("**/api/github/config", async (route) => {
			await route.fulfill({ json: config });
		});
		await page.route("**/api/github/branches?**", async (route) => {
			const url = new URL(route.request().url());
			const repo = url.searchParams.get("repo");
			expect(repo).toBe(REPO);
			await route.fulfill({
				json: {
					branches: [
						{ name: "main", protected: true },
						{ name: BRANCH, protected: false },
					],
				},
			});
		});
		await page.route(
			"**/api/github/connections/engineering/workspace",
			async (route) => {
				expect(route.request().postDataJSON()).toEqual({
					repository: REPO,
				});
				await route.fulfill({
					json: {
						setup_id: "engineering-workspace",
						stage: "ready",
						repositories: [repository],
					},
				});
			},
		);
		await page.route("**/api/github/connect/preview", async (route) => {
			previewPayload = route.request().postDataJSON();
			await route.fulfill({
				json: {
					token: "review-token",
					repository_url: `https://github.com/${REPO}`,
					branch: BRANCH,
					state: "requires_reconciliation",
					items: [
						{
							path: "apps/local.tsx",
							classification: "local_only",
						},
						{
							path: "apps/remote.tsx",
							classification: "remote_only",
						},
						{ path: "apps/shared.tsx", classification: "conflict" },
					],
				},
			});
		});
		await page.route("**/api/github/connect", async (route) => {
			connectPayload = route.request().postDataJSON();
			await route.fulfill({
				status: 202,
				json: {
					job_id: "github-settings-job",
					status: "queued",
					notification_id: "github-settings-notification",
				},
			});
		});

		await page.goto("/settings/github");
		await expect(page.getByLabel("GitHub Owner")).toHaveCount(0);
		const picker = page.getByRole("combobox", {
			name: "Connection",
			exact: true,
		});
		await expect(picker).toContainText("Select a Connection");
		await picker.click();
		await page.getByRole("option", { name: "Engineering App" }).click();
		await page
			.getByRole("combobox", { name: "Repository", exact: true })
			.click();
		await page.getByRole("option", { name: REPO }).click();
		await page.getByRole("combobox", { name: /branch/i }).click();
		await page
			.getByRole("option", { name: /release\/settings-acceptance/i })
			.click();
		await page.getByRole("button", { name: "Review connection" }).click();

		expect(previewPayload).toEqual({
			app_setup_id: "engineering-workspace",
			repository_url: REPO,
			branch: BRANCH,
		});
		const review = page.getByRole("region", {
			name: "Review workspace connection",
		});
		await expect(review).toBeVisible();
		await review.getByRole("radio", { name: /reconcile both/i }).click();
		await review
			.getByRole("radio", { name: /keep local: apps\/shared.tsx/i })
			.click();
		await review.getByRole("button", { name: "Connect GitHub" }).click();

		expect(connectPayload).toEqual({
			app_setup_id: "engineering-workspace",
			preview_token: "review-token",
			strategy: "reconcile",
			decisions: { "apps/shared.tsx": "local" },
			confirm_destructive: false,
		});
		await expect(
			page
				.getByRole("status", { name: "" })
				.filter({ hasText: "Connection queued" }),
		).toBeVisible();
	});
});

test("selects an App account and repository for Workspace Sync", async ({
	page,
	api,
}) => {
	await page.addInitScript(() => localStorage.setItem("theme", "dark"));
	await page.route("**/api/github/config", (route) =>
		route.fulfill({ json: unconfiguredConfig() }),
	);
	await page.route("**/api/github/app/setup**", (route) =>
		route.fulfill({ json: null }),
	);
	const repo = {
		id: 1,
		full_name: "example/workspace",
		default_branch: "production",
		private: true,
	};
	const me = await api.get("/auth/me");
	expect(me.ok()).toBeTruthy();
	const home = (await me.json()).organization_id;
	const connection = {
		id: "primary",
		name: "engineering",
		enabled: true,
		can_write: true,
		repositories: [repo],
		workspace_bound: false,
		app_name: "Engineering App",
		app_id: 23,
		installation_id: 23,
		installation_account: "engineering",
		organization_id: home,
		auth_kind: "app",
		solution_bindings: [],
	};
	await page.route("**/api/github/connections**", (route) =>
		route.fulfill({
			json: {
				connections: [
					connection,
					{
						...connection,
						id: "secondary",
						name: "engineering-labs",
						installation_id: 24,
						installation_account: "engineering-labs",
						repositories: [
							{
								...repo,
								full_name: "engineering-labs/workspace",
							},
						],
					},
				],
				access: {
					primary: {
						status: "verified",
						selection: "all",
						contents: "write",
						unavailable_repository_ids: [],
						account: "engineering",
					},
					secondary: {
						status: "verified",
						selection: "all",
						contents: "write",
						unavailable_repository_ids: [],
						account: "engineering-labs",
					},
				},
			},
		}),
	);
	await page.route("**/api/github/connections/primary/workspace", (route) => {
		expect(route.request().postDataJSON()).toEqual({
			repository: repo.full_name,
		});
		return route.fulfill({
			json: {
				setup_id: "saved-setup",
				stage: "ready",
				repositories: [repo],
			},
		});
	});
	await page.route("**/api/github/branches**", (route) =>
		route.fulfill({
			json: { branches: [{ name: "production", protected: true }] },
		}),
	);
	await page.goto("/settings/github");
	const picker = page.getByRole("combobox", {
		name: "Connection",
		exact: true,
	});
	await expect(picker).toContainText("Select a Connection");
	await expect(
		page.getByRole("combobox", { name: "Branch", exact: true }),
	).toBeDisabled();
	await picker.click();
	await page.getByRole("option", { name: "Engineering App" }).click();
	await page
		.getByRole("combobox", { name: "GitHub Account", exact: true })
		.click();
	await page
		.getByRole("option", { name: "engineering", exact: true })
		.click();
	await page
		.getByRole("combobox", { name: "Repository", exact: true })
		.click();
	await page.getByRole("option", { name: "example/workspace" }).click();
	await expect(
		page.getByRole("combobox", { name: "Branch", exact: true }),
	).toContainText("production");
});
