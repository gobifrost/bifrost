import { expect, test } from "./fixtures/api-fixture";

test("an administrator explores storage from the unified reporting page", async ({
	page,
}) => {
	const loaded = page.waitForResponse(
		(response) =>
			response.url().includes("/api/reports/explore/overview") &&
			response.ok(),
	);
	await page.goto("/reports/usage");
	await loaded;

	await expect(
		page.getByRole("heading", { name: "Reporting", exact: true }),
	).toBeVisible();
	await expect(page.getByRole("tab", { name: "Overview" })).toHaveAttribute(
		"data-state",
		"active",
	);

	await page.getByRole("tab", { name: "Storage" }).click();
	await expect(page.getByRole("tab", { name: "Storage" })).toHaveAttribute(
		"data-state",
		"active",
	);
	await expect(
		page.getByRole("heading", { name: "Logical Storage Ranking" }),
	).toBeVisible();
});
