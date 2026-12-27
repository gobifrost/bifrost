import { expect, type Page } from "@playwright/test";

export async function openHeaderHelp(page: Page) {
	await page
		.getByRole("button", { name: "Account menu", exact: true })
		.click();
	await page.getByRole("menuitem", { name: "Help", exact: true }).click();
}

export async function toggleHeaderAppearance(
	page: Page,
	name: "Dark Theme" | "Presentation Mode",
) {
	await page
		.getByRole("button", { name: "Account menu", exact: true })
		.click();
	await page
		.getByRole("menuitem", { name: "Appearance", exact: true })
		.click();
	const checkbox = page.getByRole("menuitemcheckbox", { name, exact: true });
	const checked = (await checkbox.getAttribute("aria-checked")) === "true";
	await checkbox.click();
	await expect(
		page.getByRole("menuitem", { name: "Appearance", exact: true }),
	).toBeHidden();
	if (name === "Dark Theme") {
		// The root class changes before the old theme stops being painted.
		await page.waitForFunction(
			(wasDark) =>
				document.documentElement.classList.contains("dark") !== wasDark,
			checked,
		);
		await page.evaluate(() => document.activeViewTransition?.finished);
	}
}

export async function openHeaderEditor(page: Page) {
	await page
		.getByRole("button", { name: "Account menu", exact: true })
		.click();
	await page.getByRole("menuitem", { name: /Open Editor \/ Shell/ }).click();
}
