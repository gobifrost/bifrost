import { test, expect } from "./fixtures/api-fixture";

test("schedule a private review, pause it and open its chat", async ({
	page,
	api,
}, testInfo) => {
	const agentResponse = await api.post("/api/agents", {
		data: {
			name: "Service Desk",
			description: "Routine test agent",
			system_prompt: "Review the service queue.",
			access_level: "authenticated",
		},
	});
	expect(agentResponse.ok(), await agentResponse.text()).toBe(true);
	const agent = await agentResponse.json();
	let conversationId: string | undefined;
	try {
		await page.goto("/chat");
		const openSidebar = page.getByRole("button", {
			name: "Open chat sidebar",
		});
		if (await openSidebar.isVisible()) await openSidebar.click();
		await page
			.getByRole("button", { name: "Routines", exact: true })
			.click();
		await expect(page).toHaveURL(/\/chat\/routines$/);
		await expect(page.getByRole("dialog")).toHaveCount(0);
		const library = page.getByRole("region", { name: "Personal Routines" });
		await library.getByRole("button", { name: "New Routine" }).click();
		await library.getByLabel("Name").fill("Urgent Ticket Review");
		await library
			.getByLabel("Instructions")
			.fill(
				"Check for urgent tickets without an owner. Summarize what changed since your last check and link to each ticket.",
			);
		await library.getByLabel("Agent", { exact: true }).click();
		await page
			.getByRole("option", { name: "Service Desk", exact: true })
			.click();
		await library.getByLabel("Repeat").click();
		await page.getByRole("option", { name: "Once", exact: true }).click();
		await library.getByLabel("Date", { exact: true }).fill("2030-06-07");
		if (process.env.PLAYWRIGHT_SCREENSHOT_ALL)
			await library.screenshot({
				path: testInfo.outputPath("routine-once.png"),
			});
		await library.getByLabel("Repeat").click();
		await page.getByRole("option", { name: "Every Hour" }).click();
		await library.getByLabel("Minute of Hour").click();
		await page.getByRole("option", { name: ":15", exact: true }).click();
		if (process.env.PLAYWRIGHT_SCREENSHOT_ALL)
			await library.screenshot({
				path: testInfo.outputPath("routine-setup.png"),
			});
		const created = page.waitForResponse(
			(r) =>
				r.url().endsWith("/api/chat/routines") &&
				r.request().method() === "POST",
		);
		await library.getByRole("button", { name: "Schedule Routine" }).click();
		const response = await created;
		expect(response.status()).toBe(201);
		const routine = await response.json();
		conversationId = routine.conversation_id;
		expect(routine.agent_id).toBe(agent.id);
		expect(routine.cadence).toBe("hourly");
		expect(routine.local_time).toBe("00:15");
		expect(routine.run_date).toBeNull();
		const pause = library.getByRole("button", {
			name: "Pause",
			exact: true,
		});
		await expect(pause).toBeVisible();
		if (process.env.PLAYWRIGHT_SCREENSHOT_ALL)
			await library.screenshot({
				path: testInfo.outputPath("routine-active.png"),
			});
		await pause.click();
		await expect(
			library.getByText("Paused", { exact: true }),
		).toBeVisible();
		await library
			.getByRole("button", { name: "Urgent Ticket Review", exact: true })
			.click();
		await expect(page).toHaveURL(
			new RegExp(`/chat/${routine.conversation_id}$`),
		);
	} finally {
		if (conversationId)
			await api.delete(`/api/chat/conversations/${conversationId}`);
		await api.delete(`/api/agents/${agent.id}`);
	}
});
