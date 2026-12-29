import { test, expect } from "./fixtures/api-fixture";
import type { Locator, Page } from "@playwright/test";

async function drag(page: Page, source: Locator, target: Locator) {
	await source.scrollIntoViewIfNeeded();
	const a = (await source.boundingBox())!;
	await page.mouse.move(a.x + a.width / 2, a.y + a.height / 2);
	await page.mouse.down();
	await page.mouse.move(a.x + a.width / 2 + 5, a.y + a.height / 2 + 5, {
		steps: 5,
	});
	await target.scrollIntoViewIfNeeded();
	const b = (await target.boundingBox())!;
	await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2, { steps: 12 });
	await expect(page.getByRole("status", { name: /^Drop at / })).toHaveCount(
		1,
	);
	await page.mouse.up();
}
test("form canvas saves a two-column row and previews it responsively @smoke", async ({
	page,
	api,
}) => {
	const unique = Date.now().toString();
	const fn = `form_canvas_${unique}`,
		path = `${fn}.py`;
	const write = await api.put("/api/files/editor/content", {
		data: {
			path,
			content: `from bifrost import workflow\n@workflow(name="${fn}")\nasync def ${fn}(first_name: str = "", email: str = ""):\n    return {"first_name": first_name, "email": email}\n`,
			encoding: "utf-8",
		},
	});
	expect(write.ok(), await write.text()).toBe(true);
	const register = await api.post("/api/workflows/register", {
		data: { path, function_name: fn },
	});
	expect(register.ok(), await register.text()).toBe(true);
	const workflow = (await register.json()) as { id: string };
	const created = await api.post("/api/forms", {
		data: {
			name: `Canvas ${unique}`,
			workflow_id: workflow.id,
			form_schema: { fields: [] },
			access_level: "authenticated",
		},
	});
	expect(created.ok(), await created.text()).toBe(true);
	const form = (await created.json()) as { id: string };
	try {
		await page.goto(`/forms/${form.id}/edit`);
		await drag(
			page,
			page.getByRole("button", { name: "Row", exact: true }),
			page.getByRole("region", { name: "Form Canvas", exact: true }),
		);
		await page
			.getByRole("combobox", { name: "Columns for row 1 in section 1" })
			.click();
		await page.getByRole("option", { name: "2 Columns", exact: true }).click();
		for (const [name, label, type, column] of [
			["first_name", "First Name", "Text Input", 1],
			["email", "Email", "Email", 2],
		] as const) {
			await drag(
				page,
				page.getByRole("button", { name: type, exact: true }),
				page.getByRole("group", {
					name: `Column ${column} of row 1 in section 1`,
					exact: true,
				}),
			);
			const dialog = page.getByRole("dialog", {
				name: "Add Field",
				exact: true,
			});
			await expect(
				dialog.getByRole("combobox", { name: "Field Type" }),
			).toHaveText(type === "Text Input" ? "Text" : "Email");
			await dialog.getByLabel(/Field Name/).fill(name);
			await dialog.getByLabel(/^Label/).fill(label);
			await dialog
				.getByRole("button", { name: "Add Field", exact: true })
				.click();
			await expect(
				page
					.getByRole("group", {
						name: `Column ${column} of row 1 in section 1`,
						exact: true,
					})
					.getByRole("button", { name: `Edit ${label}` }),
			).toBeVisible();
		}
		const save = page.waitForResponse(
			(r) =>
				r.url().endsWith(`/api/forms/${form.id}`) &&
				r.request().method() === "PATCH",
		);
		await page.getByRole("button", { name: "Save", exact: true }).click();
		const saved = await save;
		expect(saved.ok(), await saved.text()).toBe(true);
		const payload = await saved.json();
		expect(
			payload.form_schema.fields.find(
				(f: { name: string }) => f.name === "email",
			).type,
		).toBe("email");
		await page.waitForURL("**/forms");
		await page.goto(`/forms/${form.id}/edit`);
		await expect(
			page
				.getByRole("group", {
					name: "Column 2 of row 1 in section 1",
					exact: true,
				})
				.getByRole("button", { name: "Edit Email" }),
		).toBeVisible();
		await page.getByRole("tab", { name: "Preview", exact: true }).click();
		const first = page.getByLabel("First Name", { exact: true }),
			email = page.getByLabel("Email", { exact: true });
		await expect(first).toBeVisible();
		await expect(email).toBeVisible();
		expect((await first.boundingBox())!.y).toBeCloseTo(
			(await email.boundingBox())!.y,
			0,
		);
		await page.setViewportSize({ width: 390, height: 844 });
		await expect
			.poll(
				async () =>
					((await email.boundingBox())?.y ?? 0) >
					((await first.boundingBox())?.y ?? 0),
			)
			.toBe(true);
	} finally {
		await api.delete(`/api/forms/${form.id}`);
		await api.delete(`/api/workflows/${workflow.id}`);
		await api.delete("/api/files", { params: { path } });
	}
});
