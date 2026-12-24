import { test, expect } from "./fixtures/api-fixture";

type GitHubConfig = {
	configured: boolean;
	token_saved: boolean;
	repo_url: string | null;
	branch: string | null;
	backup_path: string | null;
};

const REPO = "fixture-owner/settings-acceptance";
const CREATED_REPO = "fixture-owner/settings-created";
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
	}, testInfo) => {
		await page.addInitScript(() => localStorage.setItem("theme", "light"));
		const config = unconfiguredConfig();
		await page.route("**/api/github/app/setup**", (route) =>
			route.fulfill({ json: null }),
		);
		await page.route("**/api/github/connections?**", (route) =>
			route.fulfill({ json: { connections: [] } }),
		);
		let validateCalls = 0;
		let previewPayload: unknown;
		let connectPayload: unknown;
		const repositories = [
			{ full_name: REPO, private: true },
			{ full_name: "fixture-owner/secondary", private: false },
		];

		await page.route("**/api/github/config", async (route) => {
			await route.fulfill({ json: config });
		});
		await page.route("**/api/github/validate", async (route) => {
			validateCalls += 1;
			await route.fulfill({
				json: {
					repositories,
					detected_repo: null,
				},
			});
		});
		await page.route("**/api/github/branches?**", async (route) => {
			const url = new URL(route.request().url());
			const repo = url.searchParams.get("repo");
			expect([REPO, CREATED_REPO]).toContain(repo);
			await route.fulfill({
				json: {
					branches:
						repo === CREATED_REPO
							? [{ name: "main", protected: false }]
							: [
									{ name: "main", protected: true },
									{ name: BRANCH, protected: false },
								],
				},
			});
		});
		await page.route("**/api/github/create-repository", async (route) => {
			const payload = route.request().postDataJSON() as {
				name: string;
				description: string | null;
				private: boolean;
				organization: string | null;
			};
			expect(payload).toMatchObject({
				name: "settings-created",
				description: "Created from settings acceptance",
				private: true,
				organization: null,
			});
			await route.fulfill({
				json: {
					full_name: CREATED_REPO,
					private: true,
				},
			});
		});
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
		await page
			.getByRole("combobox", { name: "Connection", exact: true })
			.click();
		await page.getByRole("option", { name: /GitHub App/ }).click();
		await expect(page.getByLabel("GitHub Owner")).toBeVisible();
		if (process.env.PLAYWRIGHT_SCREENSHOT_ALL === "1") {
			await page.setViewportSize({ width: 1440, height: 1150 });
			await page.getByLabel("GitHub Owner").fill("example");
			await page.getByLabel("GitHub Owner").blur();
			await page.screenshot({
				path: testInfo.outputPath("workspace-sync-light.png"),
			});
		}
		await page
			.getByRole("switch", { name: "Use a Personal Access Token" })
			.click();

		await page
			.getByLabel("GitHub Personal Access Token")
			.fill("ghp_fixture_token");
		await page.getByRole("button", { name: "Validate" }).click();
		await expect(
			page.getByRole("status").filter({ hasText: "Token validated." }),
		).toBeVisible();
		expect(validateCalls).toBe(1);

		await page.getByRole("combobox", { name: /repository/i }).click();
		await page
			.getByRole("option", {
				name: /fixture-owner\/settings-acceptance/i,
			})
			.click();
		await page.getByRole("combobox", { name: /branch/i }).click();
		await page
			.getByRole("option", { name: /release\/settings-acceptance/i })
			.click();

		await page.getByRole("button", { name: "Create New" }).click();
		await page.getByLabel("Repository Name").fill("settings-created");
		await page
			.getByLabel("Description (Optional)")
			.fill("Created from settings acceptance");
		await page.getByRole("button", { name: "Create Repository" }).click();
		await expect(page.getByRole("dialog")).not.toBeVisible();

		await page.getByRole("combobox", { name: /repository/i }).click();
		await page
			.getByRole("option", {
				name: /fixture-owner\/settings-acceptance/i,
			})
			.click();
		await page.getByRole("combobox", { name: /branch/i }).click();
		await page
			.getByRole("option", { name: /release\/settings-acceptance/i })
			.click();
		await page.getByRole("button", { name: "Review connection" }).click();

		expect(previewPayload).toEqual({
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
		if (process.env.PLAYWRIGHT_SCREENSHOT_ALL === "1") {
			await expect(page.locator("[data-sonner-toast]")).toHaveCount(0);
			await review.scrollIntoViewIfNeeded();
			await page.screenshot({
				path: testInfo.outputPath("review-light.png"),
				animations: "disabled",
			});
		}
		await review.getByRole("button", { name: "Connect GitHub" }).click();

		expect(connectPayload).toEqual({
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

test("selects a saved write connection and repository for Workspace Sync", async ({
	page,
	api,
}, testInfo) => {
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
	const customer = "28870b7e-8220-44d4-a8a6-652069446aae";
	await page.route("**/api/organizations**", (route) =>
		route.fulfill({
			json: [
				{ id: customer, name: "Northwind" },
				...(home ? [{ id: home, name: "Engineering Team" }] : []),
			],
		}),
	);
	const connection = {
		id: "primary",
		name: "Engineering",
		enabled: true,
		can_write: true,
		repositories: [repo],
		workspace_bound: false,
		app_name: "Engineering App",
		installation_id: 23,
		organization_id: home,
	};
	await page.route("**/api/github/connections?**", (route) =>
		route.fulfill({
			json: {
				connections: [
					connection,
					{
						...connection,
						id: "secondary",
						name: "Solution Catalog",
						organization_id: customer,
						can_write: false,
						repositories: [
							{ ...repo, full_name: "example/solutions" },
						],
					},
				],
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
	await expect(page.getByText("Northwind", { exact: true })).toBeVisible();
	await expect(picker).toContainText("Engineering");
	await expect(
		page.getByRole("combobox", { name: "Branch", exact: true }),
	).toBeDisabled();
	await picker.click();
	await expect(
		page.getByRole("option", { name: "Solution Catalog" }),
	).toHaveCount(0);
	await page.getByRole("option", { name: "Engineering" }).click();
	await page
		.getByRole("combobox", { name: "Repository", exact: true })
		.click();
	await page.getByRole("option", { name: "example/workspace" }).click();
	await expect(
		page.getByRole("combobox", { name: "Branch", exact: true }),
	).toContainText("production");
	if (process.env.PLAYWRIGHT_SCREENSHOT_ALL === "1") {
		await page.setViewportSize({ width: 1440, height: 1150 });
		await page
			.getByRole("heading", { name: "GitHub", exact: true })
			.scrollIntoViewIfNeeded();
		await page.screenshot({
			path: testInfo.outputPath("solution-repositories-dark.png"),
		});
		await page
			.getByRole("button", { name: "Add Connection", exact: true })
			.click();
		await page
			.getByLabel("GitHub Owner", { exact: true })
			.first()
			.waitFor();
		await page
			.getByRole("button", { name: "Create GitHub App" })
			.first()
			.scrollIntoViewIfNeeded();
		await page.screenshot({
			path: testInfo.outputPath("add-connection.png"),
			animations: "disabled",
		});
		const tokenSwitch = page.getByRole("switch", {
			name: "Use a Personal Access Token",
		});
		await expect(tokenSwitch).not.toBeChecked();
		await tokenSwitch.click();
		const save = page.getByRole("button", { name: "Save Connection" });
		await expect(save).toBeVisible();
		await save.scrollIntoViewIfNeeded();
		await page.screenshot({
			path: testInfo.outputPath("add-token.png"),
			animations: "disabled",
		});
		await tokenSwitch.click();
		await expect(save).toBeHidden();
		await page.getByRole("button", { name: "Close Setup" }).click();
		await page.setViewportSize({ width: 390, height: 844 });
		await expect(picker).toBeVisible();
		await page
			.getByRole("heading", { name: "GitHub", exact: true })
			.scrollIntoViewIfNeeded();
		await page.screenshot({
			path: testInfo.outputPath("solution-repositories-mobile.png"),
			animations: "disabled",
		});
		await page.setViewportSize({ width: 1440, height: 1150 });
	}
});
