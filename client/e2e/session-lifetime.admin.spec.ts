import { expect, test } from "./fixtures/api-fixture";

test("an administrator can save the maximum session lifetime without SSO", async ({
	page,
	api,
}) => {
	await page.goto("/settings/sso");
	const days = page.getByLabel("Maximum Session Lifetime (Days)");
	await expect(days).toBeVisible();
	const original = Number(await days.inputValue());
	const changed = original === 14 ? 21 : 14;
	try {
		await days.fill(String(changed));
		await page.getByRole("button", { name: "Save Session Lifetime" }).click();
		await expect(page.getByText("Session lifetime updated")).toBeVisible();
		await page.reload();
		await expect(days).toHaveValue(String(changed));
	} finally {
		const restored = await api.patch("/api/settings/oauth/login-preference", {
			data: { maximum_session_days: original },
		});
		expect(restored.ok()).toBe(true);
	}
});
