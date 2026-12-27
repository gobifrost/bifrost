import { test, expect } from "./fixtures/api-fixture";
import { seedAgentViaPage } from "./setup/seed-agent";

test("An administrator can allow a new knowledge destination and reopen it", async ({
	page,
	api,
}) => {
	const agent = await seedAgentViaPage(page, {
		namePrefix: "Ticket knowledge " + Date.now(),
	});
	try {
		await page.goto(`/agents/${agent.id}`);
		await page.getByRole("tab", { name: "Settings" }).click();
		await page
			.getByRole("combobox", { name: "Tools", exact: true })
			.click();
		await page.getByPlaceholder("Search tools…").fill("Create Knowledge");
		await page.getByRole("option", { name: /create_knowledge/i }).click();
		await page.keyboard.press("Escape");
		await page
			.getByRole("switch", { name: "Allow new namespaces" })
			.click();
		await page.getByLabel("New namespace name").fill("Ticketing standards");
		await page.getByRole("button", { name: "Add destination" }).click();
		const saved = page.waitForResponse(
			(response) =>
				response.url().endsWith(`/api/agents/${agent.id}`) &&
				["PATCH", "PUT"].includes(response.request().method()),
		);
		await page.getByRole("button", { name: /save changes/i }).click();
		expect((await saved).ok()).toBeTruthy();
		await page.reload();
		await page.getByRole("tab", { name: "Settings" }).click();
		await expect(
			page.getByRole("switch", { name: "Allow new namespaces" }),
		).toBeChecked();
		await expect(
			page.getByText("Ticketing standards", { exact: true }),
		).toBeVisible();
	} finally {
		expect((await api.delete(`/api/agents/${agent.id}`)).ok()).toBeTruthy();
	}
});
