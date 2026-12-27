import { toggleHeaderAppearance } from "./helpers/header";
import { expect, test } from "./fixtures/api-fixture";
import { createFreshBrowserContext } from "./fixtures/human-auth";

test("a shared DM opens as read-only correspondence and revocation removes access", async ({
	api,
	browser,
}, testInfo) => {
	const reader = await createFreshBrowserContext(browser, "org1_user");
	try {
		const me = await reader.request.get("/api/auth/me");
		expect(me.ok()).toBe(true);
		const user = await me.json();
		const ref = crypto.randomUUID();
		const title = "Document Relationship Fields";
		const text = "Can we add the missing field type to the docs?";
		const address = {
			tenant_id: "synthetic-discord",
			subject: "discord.dm",
			external_conversation_id: ref,
		};
		async function append(
			external_message_id: string,
			content: string,
			author: string,
			sent: boolean,
		) {
			const saved = await api.post("/api/threads/append", {
				data: {
					address,
					organization_id: user.organization_id,
					external_message_id,
					content,
					author,
					sent,
				},
			});
			expect(saved.ok(), await saved.text()).toBe(true);
			return (await saved.json()).thread_id;
		}
		const id = await append("question", text, "Jordan Lee", false);
		await append(
			"reply-1",
			"I’m checking the table guide now.",
			"Dispatch",
			true,
		);
		await append(
			"reply-2",
			"I found the gap. The guide lists text and number fields, but leaves out relationships.",
			"Dispatch",
			true,
		);
		await append(
			"follow-up",
			"Thanks! Can you include an example with two linked tables?",
			"Jordan Lee",
			false,
		);
		const share = `/api/threads/${id}/share`;
		const granted = await api.post(share, {
			data: { user_ids: [user.id] },
		});
		expect(granted.ok(), await granted.text()).toBe(true);
		const { grants } = await granted.json();
		try {
			const page = await reader.newPage();
			// The opening message is visible while the background job runs.
			// React Query fetches the completed details on its notification.
			const presented = page.waitForResponse(async (response) => {
				if (
					response.request().method() !== "GET" ||
					!response.url().endsWith(`/api/chat/conversations/${id}`) ||
					!response.ok()
				) return false;
				return (await response.json()).needs_presentation === false;
			});
			await page.goto(`/chat/${id}`);
			await expect(page.getByText(text, { exact: true }).last()).toBeVisible();
			await presented;
			await expect(
				page.getByRole("heading", { name: title }),
			).toBeVisible();
			await expect(
				page.getByRole("button", { name: `Open ${title}` }),
			).toHaveAccessibleDescription("Discord DM · Read Only");
			await expect(
				page.getByText("Jordan Lee", { exact: true }).first(),
			).toBeVisible();
			const replies = page.getByRole("article", { name: "Assistant message" });
			await expect(replies).toHaveCount(2);
			await expect(replies.first()).toContainText("Dispatch");
			await expect(replies.first()).toContainText("I’m checking");
			await expect(replies.last()).toContainText("I found the gap");
			await expect(page.getByText(/Worked for|discord\.dm/)).toHaveCount(
				0,
			);
			await expect(page.getByText(ref, { exact: false })).toHaveCount(0);
			await expect(page.locator("[data-thread-composer]")).toHaveCount(0);
			if (process.env.PLAYWRIGHT_SCREENSHOT_ALL) {
				const capture = async () => {
					const dark = await page
						.locator("html")
						.evaluate((el) => el.classList.contains("dark"));
					await page.screenshot({
						path: testInfo.outputPath(
							dark ? "shared-dark.png" : "shared-light.png",
						),
						animations: "disabled",
					});
				};
				await capture();
				await toggleHeaderAppearance(page, "Dark Theme");
				await capture();
			}
		} finally {
			const revoked = await api.delete(`${share}/${grants[0].id}`);
			expect(revoked.status()).toBe(204);
		}
		const denied = await reader.request.get(
			`/api/chat/conversations/${id}/state`,
		);
		expect(denied.status()).toBe(404);
	} finally {
		await reader.close();
	}
});
