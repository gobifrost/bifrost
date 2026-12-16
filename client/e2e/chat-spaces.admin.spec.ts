import { randomUUID } from "node:crypto";
import { test, expect } from "./fixtures/api-fixture";

test("a chat can be filed and reopened after its space is removed", async ({ page, api }) => {
	const name = `Review ${randomUUID()}`;
	const response = await api.post("/api/chat/conversations", {
		data: { title: "Prepare the weekly review" },
	});
	expect(response.ok()).toBe(true);
	const chat = await response.json();
	let spaceId: string | undefined;
	try {
		await page.goto(`/chat/${chat.id}`);
		const openSidebar = page.getByRole("button", { name: "Open chat sidebar" });
		if (await openSidebar.isVisible()) await openSidebar.click();
		await page.getByRole("button", { name: "Create Space", exact: true }).click();
		const dialog = page.getByRole("dialog", { name: "Create Space" });
		await dialog.getByRole("textbox", { name: "Name" }).fill(name);
		await dialog.getByRole("button", { name: "Development", exact: true }).click();
		const created = page.waitForResponse(r => r.url().endsWith("/api/chat/spaces") && r.request().method() === "POST");
		await dialog.getByRole("button", { name: "Create", exact: true }).click();
		spaceId = (await (await created).json()).id;
		await page.getByRole("button", { name: "Move chat to space" }).click();
		const destination = page.getByRole("menuitem", { name, exact: true });
		const labels = page.getByRole("menu").filter({ has: destination }).locator('[role="menuitem"] > span');
		await expect(destination).toBeVisible();
		expect(await labels.evaluateAll(nodes => new Set(nodes.map(node => node.getBoundingClientRect().left)).size)).toBe(1);
		await destination.click();
		await expect.poll(async () => (await (await api.get(`/api/chat/conversations/${chat.id}`)).json()).space_id).toBe(spaceId);
		await page.reload();
		const savedSpace = page.getByRole("button", { name, exact: true });
		await expect(savedSpace.locator("svg.lucide-git-pull-request")).toBeVisible();
		await savedSpace.click();
		await expect(page.getByRole("heading", { name: chat.title, exact: true })).toBeVisible();
		await page.getByRole("button", { name, exact: true }).click({ button: "right" });
		await page.getByRole("menuitem", { name: "Delete Space" }).click();
		await page.getByRole("alertdialog").getByRole("button", { name: "Delete Space" }).click();
		await expect(page.getByRole("button", { name, exact: true })).toHaveCount(0);
		await page.reload();
		await expect(page.getByRole("heading", { name: chat.title, exact: true })).toBeVisible();
		const kept = await api.get(`/api/chat/conversations/${chat.id}`);
		expect((await kept.json()).space_id).toBeNull();
		spaceId = undefined;
	} finally {
		if (spaceId) await api.delete(`/api/chat/spaces/${spaceId}`);
		await api.delete(`/api/chat/conversations/${chat.id}`);
	}
});

test("changes the order of two Next Up chats and snoozes one until tomorrow", async ({ page, api }) => {
	const chats: { id: string; title: string }[] = [];
	try {
		for (const title of ["Review first proposal", "Review second proposal"]) {
			const response = await api.post("/api/chat/conversations", { data: { title } });
			expect(response.ok()).toBe(true);
			chats.push(await response.json());
		}
		await page.goto("/chat");
		const row = (name: string) => page.getByRole("button", { name, exact: true });
		for (const chat of chats) {
			await row(`Chat actions for ${chat.title}`).click();
			await page.getByRole("menuitem", { name: "Add to Next Up" }).click();
			await expect(page.getByRole("navigation", { name: "Resume Next Up" }).getByRole("link", { name: chat.title })).toBeVisible();
		}
		await row(`Reorder ${chats[0].title}`).dragTo(row(`Open ${chats[1].title}`));
		const landing = page.getByRole("navigation", { name: "Resume Next Up" });
		await expect(landing.getByRole("link").first()).toHaveAttribute("href", `/chat/${chats[1].id}`);
		await row(`Chat actions for ${chats[1].title}`).click();
		await page.getByRole("menuitem", { name: /Snooze/ }).click();
		await page.getByRole("dialog").getByRole("button", { name: /Tomorrow Morning/ }).click();
		await expect(landing.getByRole("link", { name: chats[1].title })).toHaveCount(0);
		await page.reload();
		await expect(landing.getByRole("link").first()).toHaveAttribute("href", `/chat/${chats[0].id}`);
		await expect(page.getByRole("button", { name: /^Snoozed/i })).toBeVisible();
	} finally {
		for (const chat of chats) await api.delete(`/api/chat/conversations/${chat.id}`);
	}
});

test("finds a chat by its personal label after reload", async ({ page, api }) => {
	const title = `Estimate ${randomUUID()}`;
	const label = `Review ${randomUUID()}`;
	const created = await api.post("/api/chat/conversations", { data: { title } });
	expect(created.ok()).toBe(true);
	const chat = await created.json();
	try {
		await page.goto("/chat");
		const actions = page.getByRole("button", { name: `Chat actions for ${title}` });
		await actions.click();
		const menu = page.getByRole("menu");
		const labelAction = page.getByRole("menuitem", { name: "Set Label" });
		await expect(labelAction).toBeVisible();
		const choices = await menu.getByRole("menuitem").allTextContents();
		await page.keyboard.press("Escape");
		await expect(menu).toBeHidden();
		await page.getByRole("button", { name: `Open ${title}` }).click({ button: "right" });
		await expect(menu.getByRole("menuitem")).toHaveText(choices);
		await labelAction.click();
		const picker = page.getByRole("dialog", { name: "Set Chat Label" });
		await picker.getByRole("combobox").fill(label);
		await picker.getByRole("option", { name: `Create “${label}”` }).click();
		await expect(picker).toBeHidden();
		await page.reload();
		await page.getByRole("button", { name: "Search Chats" }).click();
		const search = page.getByRole("dialog", { name: "Search Chats" });
		await search.getByRole("combobox").fill(label);
		await expect(search.getByRole("option")).toHaveCount(1);
		await search.getByRole("option", { name: new RegExp(title) }).click();
		await expect(page).toHaveURL(new RegExp(`/chat/${chat.id}$`));
	} finally {
		await api.delete(`/api/chat/conversations/${chat.id}`);
	}
});
