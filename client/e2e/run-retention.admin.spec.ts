import { expect, test } from "./fixtures/api-fixture";

test("changes the run history window and previews a run from Maintenance", async ({
	page,
}) => {
	await page.goto("/settings/maintenance");

	const card = page
		.locator('[data-slot="card"]')
		.filter({ has: page.getByText("Run history", { exact: true }) });
	await expect(card).toBeVisible();
	const days = card.getByLabel("Keep finished runs and events (days)");
	await expect(days).toHaveValue("30");

	// Lengthening the window saves on blur, with no confirmation.
	await days.fill("45");
	await days.blur();
	await expect(page.getByText("Run history settings saved")).toBeVisible();

	await page.reload();
	await expect(days).toHaveValue("45");

	const archivePayloads = card.getByRole("switch", {
		name: "Archive completed payloads",
	});
	await expect(archivePayloads).not.toBeChecked();
	async function setArchive(enabled: boolean) {
		const saved = page.waitForResponse(response =>
			response.request().method() === "PUT" &&
			response.url().endsWith("/api/maintenance/run-retention/settings"),
		);
		await archivePayloads.click();
		const response = await saved;
		expect(response.ok()).toBe(true);
		expect((await response.json()).settings.payload_days).toBe(enabled ? 7 : null);
		await expect(archivePayloads).toBeChecked({ checked: enabled });
	}
	await setArchive(true);
	await expect(
		card.getByLabel("Archive completed payloads after (days)"),
	).toHaveValue("7");
	await setArchive(false);

	await card.getByRole("button", { name: "Preview" }).click();
	// Preview is a PlatformJob: claim plus child-process start puts its floor at 4-6s.
	await expect(
		card.getByRole("status").filter({
			hasText:
				/^(Would delete \d[\d,]* workflow runs?|Nothing to delete\.)/,
		}),
	).toBeVisible({ timeout: 30_000 });

	// Shortening it back asks first, because deletion is permanent.
	await days.fill("30");
	await days.blur();
	// The archive toggles above each saved too, so their toasts may still be
	// showing: tie this save to its own request rather than to toast text.
	const confirmed = page.waitForResponse(response =>
		response.request().method() === "PUT" &&
		response.url().endsWith("/api/maintenance/run-retention/settings"),
	);
	await page.getByRole("button", { name: "Delete and save" }).click();
	const response = await confirmed;
	expect(response.ok()).toBe(true);
	expect((await response.json()).settings.days).toBe(30);
	await expect(page.getByText("Run history settings saved").last()).toBeVisible();

	await page.reload();
	await expect(days).toHaveValue("30");
});
