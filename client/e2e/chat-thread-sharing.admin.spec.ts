import { expect, test } from "./fixtures/api-fixture";
import { createFreshBrowserContext } from "./fixtures/human-auth";

test("a shared ticket opens as read-only correspondence and revocation removes access", async ({
	api,
	browser,
}) => {
	const reader = await createFreshBrowserContext(browser, "org1_user");
	try {
		const me = await reader.request.get("/api/auth/me");
		expect(me.ok()).toBe(true);
		const user = await me.json();
		const ref = crypto.randomUUID();
		const text = `Can we confirm the delivery for ${ref}?`;
		const saved = await api.post("/api/threads/append", {
			data: {
				address: {
					tenant_id: "synthetic-halo",
					subject: "ticket.public",
					external_conversation_id: ref,
				},
				organization_id: user.organization_id,
				external_message_id: "action-1",
				author: "Sample Vendor",
				content: text,
			},
		});
		expect(saved.ok(), await saved.text()).toBe(true);
		const { thread_id: id } = await saved.json();
		const share = `/api/threads/${id}/share`;
		const granted = await api.post(share, { data: { user_ids: [user.id] } });
		expect(granted.ok(), await granted.text()).toBe(true);
		const { grants } = await granted.json();
		try {
			const page = await reader.newPage();
			await page.goto(`/chat/${id}`);
			await expect(page.getByText(text, { exact: true }).first()).toBeVisible();
			await expect(page.getByText("Sample Vendor", { exact: true })).toBeVisible();
			await expect(page.getByPlaceholder("Shared external thread")).toBeDisabled();
		} finally {
			const revoked = await api.delete(`${share}/${grants[0].id}`);
			expect(revoked.status()).toBe(204);
		}
		const denied = await reader.request.get(`/api/chat/conversations/${id}/state`);
		expect(denied.status()).toBe(404);
	} finally {
		await reader.close();
	}
});
