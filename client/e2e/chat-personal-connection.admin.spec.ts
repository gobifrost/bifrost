import { expect, test } from "./fixtures/api-fixture";

type Conversation = { id: string };

async function expectOk(response: { ok(): boolean; text(): Promise<string> }) {
	expect(response.ok(), await response.text()).toBe(true);
}

test("[CHAT-CONNECTION-01 desktop] reconnects the current user without replaying the interrupted Chat turn", async ({
	page,
	api,
	context,
}, testInfo) => {
	const conversationResponse = await api.post("/api/chat/conversations", {
		data: { channel: "chat", title: "Calendar reconnect fixture" },
	});
	await expectOk(conversationResponse);
	const { id: conversationId } =
		(await conversationResponse.json()) as Conversation;
	const integrationId = "3d7f925b-9773-4e7f-861c-08333f1e0f19";
	const now = "2026-12-13T00:00:00.000Z";
	let connected = false;
	let chatRunPosts = 0;
	const messages = [
		{
			id: "6d510af5-8ab3-43b7-9f9d-83904e57c8a1",
			conversation_id: conversationId,
			role: "user",
			content: "Create the calendar appointment.",
			attachments: [],
			sequence: 1,
			created_at: now,
		},
		{
			id: "c05da8ea-4b09-49b9-8e9d-2a5dc9a9c5e2",
			conversation_id: conversationId,
			role: "tool_call",
			content: null,
			attachments: [],
			tool_call_id: "calendar-call",
			tool_name: "calendar_create",
			tool_state: "error",
			tool_result: {
				error: "Reconnect Calendar before continuing.",
				error_type: "needs_reauth",
				metadata: {
					status: "Failed",
					details: {
						kind: "integration",
						connection_id: integrationId,
						connection_name: "Calendar",
						provider_display_name: "Microsoft 365",
						reauth_url: `/me/connections/integration/${integrationId}/connect`,
						reason: "reconnect",
						requirement_ref: `integration:${integrationId}:default`,
					},
				},
			},
			tool_input: { title: "Quarterly planning" },
			duration_ms: 10,
			sequence: 2,
			created_at: "2026-12-13T00:00:01.000Z",
		},
		{
			id: "17fc3d8c-e703-4188-a059-f01e04c8fb13",
			conversation_id: conversationId,
			role: "assistant",
			content:
				"Your appointment has not been created because the calendar connection needs attention.",
			attachments: [],
			duration_ms: 10,
			sequence: 3,
			created_at: "2026-12-13T00:00:02.000Z",
		},
	];

	const connectionRow = () => [
		{
			integration_id: integrationId,
			definition_id: integrationId,
			instance_key: "default",
			connection_name: "Calendar",
			logo_url: null,
			status: connected ? "connected" : "needs_reconnect",
			reauth_url: `/me/connections/integration/${integrationId}/connect`,
			requested_scopes: ["Calendars.ReadWrite"],
			fields: [],
			missing_field_keys: [],
			expires_at: null,
		},
	];

	page.on("request", (request) => {
		const url = new URL(request.url());
		if (request.method() === "POST" && url.pathname === "/api/chat/runs") {
			chatRunPosts += 1;
		}
	});

	await page.route(
		`**/api/chat/conversations/${conversationId}/messages**`,
		(route) => route.fulfill({ json: messages }),
	);
	await page.route(
		`**/api/chat/conversations/${conversationId}/state`,
		async (route) => {
			const response = await route.fetch();
			const state = (await response.json()) as Record<string, unknown>;
			await route.fulfill({
				response,
				json: { ...state, active_run: null, events: [], messages },
			});
		},
	);
	await page.route("**/api/integrations/personal-connections", (route) =>
		route.fulfill({ json: connectionRow() }),
	);
	await page.route(
		`**/api/integrations/${integrationId}/personal/oauth/authorize`,
		(route) =>
			route.fulfill({
				json: {
					authorization_url: new URL(
						"/oauth/chat-calendar-connected",
						page.url(),
					).href,
					state: "chat-fixture",
				},
			}),
	);
	await context.route("**/oauth/chat-calendar-connected", (route) => {
		connected = true;
		return route.fulfill({
			contentType: "text/html",
			body: `<script>window.opener.postMessage({type: "personal_oauth_success", connection_id: "${integrationId}"}, window.location.origin); window.close();</script>`,
		});
	});

	try {
		const state = `**/api/chat/conversations/${conversationId}/state`;
		const [loaded] = await Promise.all([
			page.waitForResponse(state),
			page.goto(`/chat/${conversationId}`),
		]);
		expect(loaded.ok()).toBe(true);
		await expect(
			page.getByText("Create the calendar appointment."),
		).toBeVisible();
		await expect(
			page.getByText(
				"Your appointment has not been created because the calendar connection needs attention.",
			),
		).toBeVisible();

		await expect(
			page.getByRole("button", { name: /Worked for .*1 tool call/ }),
		).toHaveAttribute("aria-expanded", "false");
		await expect(
			page.getByText(/Signing in won’t repeat this action/),
		).toBeVisible();
		await expect(
			page.getByRole("button", { name: "Reconnect", exact: true }),
		).toBeVisible();
		if (process.env.PLAYWRIGHT_SCREENSHOT_ALL) {
			await page.screenshot({
				path: testInfo.outputPath("chat-reconnect.png"),
				animations: "disabled",
			});
		}
		const assistant = page.getByRole("article", {
			name: "Assistant message",
		});
		const copy = assistant.getByRole("button", { name: "Copy message" });
		const reconnect = page.getByRole("button", {
			name: "Reconnect",
			exact: true,
		});
		const original = await reconnect.boundingBox();
		await assistant.hover();
		await expect(copy).toBeInViewport();
		await copy.click({ trial: true });
		expect(await reconnect.boundingBox()).toEqual(original);
		const desktop = page.viewportSize()!;
		await page.setViewportSize({ width: 390, height: 844 });
		const note = page.getByText(/Signing in won’t repeat this action/);
		const response = page.getByText(
			/Your appointment has not been created/,
		);
		await expect(note).toBeVisible();
		expect((await note.boundingBox())!.x).toBeCloseTo(
			(await response.boundingBox())!.x,
			0,
		);
		if (process.env.PLAYWRIGHT_SCREENSHOT_ALL) {
			await page.screenshot({
				path: testInfo.outputPath("chat-mobile.png"),
				animations: "disabled",
			});
		}
		await page.setViewportSize(desktop);
		const popupPromise = page.waitForEvent("popup");
		await page
			.getByRole("button", { name: "Reconnect", exact: true })
			.click();
		const popup = await popupPromise;
		await expect(
			page
				.getByTestId("needs-reauth-card")
				.getByText("Connected", { exact: true }),
		).toBeVisible();
		await expect.poll(() => popup.isClosed()).toBe(true);
		expect(chatRunPosts).toBe(0);

		const [restored] = await Promise.all([
			page.waitForResponse(state),
			page.reload(),
		]);
		expect(restored.ok()).toBe(true);
		await expect(
			page.getByText("Create the calendar appointment."),
		).toBeVisible();
		await expect(
			page.getByRole("button", { name: /Worked for .*1 tool call/ }),
		).toHaveAttribute("aria-expanded", "false");
		await expect(
			page.getByText(/Signing in won’t repeat this action/),
		).toBeVisible();
		await expect(
			page
				.getByTestId("needs-reauth-card")
				.getByText("Connected", { exact: true }),
		).toBeVisible();
		await page
			.getByRole("button", { name: /Worked for .*1 tool call/ })
			.click();
		await expect(
			page.getByText("calendar_create", { exact: true }),
		).toBeVisible();
		if (process.env.PLAYWRIGHT_SCREENSHOT_ALL) {
			await page.screenshot({
				path: testInfo.outputPath("tool-activity.png"),
				animations: "disabled",
			});
		}
		expect(chatRunPosts).toBe(0);
	} finally {
		const deleted = await api.delete(
			`/api/chat/conversations/${conversationId}`,
		);
		expect([204, 404]).toContain(deleted.status());
	}
});
