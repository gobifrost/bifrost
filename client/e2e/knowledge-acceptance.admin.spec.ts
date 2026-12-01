/**
 * Knowledge Acceptance (Admin)
 *
 * Primary persisted journey for Knowledge: configure local fixture embeddings,
 * create a document with a screenshot in Global scope, find it by the image
 * description, and verify that the document drawer loads the saved screenshot.
 * Delete the document and restore the suite's model settings.
 */

import { createHash } from "node:crypto";
import { expect, test } from "./fixtures/api-fixture";
import type { APIResponse, Page } from "./fixtures/api-fixture";
import type { AuthedApi } from "./fixtures/api-fixture";

type EmbeddingConfig = {
	connection_id: string | null;
	model: string;
	is_configured: boolean;
};

type KnowledgeDocument = {
	id: string;
	namespace: string;
	key: string | null;
	content: string;
	organization_id: string | null;
};

const UNIQUE = `${Date.now()}-${Math.floor(Math.random() * 10000)}`;
const NAMESPACE = `e2e-knowledge-${UNIQUE}`;
const DOCUMENT_KEY = `knowledge-primary-${UNIQUE}`;
const SENTINEL = `northwind-knowledge-sentinel-${UNIQUE}`;
const DOCUMENT_CONTENT = [
	`# ${DOCUMENT_KEY}`,
	"",
	`Use ${SENTINEL} when validating the Knowledge acceptance journey.`,
	"This content must be persisted, searchable, readable, and deleted through the UI.",
].join("\n");
const FIXTURE_EMBEDDING_MODEL = "fixture-embedding";
const FIXTURE_VISION_MODEL = "fixture-knowledge-vision";
const FIXTURE_ENDPOINT = "http://scheduler-fixtures:8080/v1";
const SCREENSHOT = "settings.png";
const CAPTION_QUERY = "BitLocker recovery key escrow";
const PNG = Buffer.from(
	"iVBORw0KGgoAAAANSUhEUgAAAAwAAAAMCAIAAADZF8uwAAAAF0lEQVR4nGNkYPjPQAgwEVQxqmgAFAEAzeIBF9J2MTQAAAAASUVORK5CYII=",
	"base64",
);

let createdDocument: KnowledgeDocument | null = null;
let fixtureConnectionId: string | null = null;
let fixtureVisionProfileId: string | null = null;
let previousChatProfileId: string | null = null;

async function expectApiStatus(response: APIResponse, label: string) {
	if (!response.ok()) {
		expect(
			response.ok(),
			`${label}: ${response.status()} ${await response.text()}`,
		).toBe(true);
	}
}

async function readEmbeddingConfig(api: AuthedApi): Promise<EmbeddingConfig> {
	const response = await api.get("/api/admin/llm/embedding-config");
	await expectApiStatus(response, "read embedding config");
	return (await response.json()) as EmbeddingConfig;
}

async function createFixtureEmbeddingConnection(api: AuthedApi) {
	const response = await api.post("/api/admin/ai/connections", {
		data: {
			name: `Knowledge E2E Fixture Embeddings ${UNIQUE}`,
			provider: "openai_compatible",
			api_key: "fixture-key",
			endpoint: FIXTURE_ENDPOINT,
		},
	});
	await expectApiStatus(response, "create fixture embedding connection");
	const connection = (await response.json()) as { id: string };
	fixtureConnectionId = connection.id;
	return connection.id;
}

async function configureEmbeddings(api: AuthedApi, connectionId: string) {
	const response = await api.post("/api/admin/llm/embedding-config", {
		data: {
			connection_id: connectionId,
			model: FIXTURE_EMBEDDING_MODEL,
			confirm_reindex: true,
		},
	});
	await expectApiStatus(response, "configure fixture embeddings");
	const body = (await response.json()) as { saved: boolean };
	expect(body.saved, "fixture embedding config should be saved").toBe(true);
}

async function setChatDefault(api: AuthedApi, profileId: string) {
	const response = await api.put("/api/admin/ai/assignments/chat_default", {
		data: { profile_id: profileId },
	});
	await expectApiStatus(response, "set default Chat model");
}

async function configureVision(api: AuthedApi, connectionId: string) {
	const assignments = await api.get("/api/admin/ai/assignments");
	await expectApiStatus(assignments, "read default Chat model");
	const current = (
		(await assignments.json()) as Array<{
			assignment_key: string;
			profile_id: string;
		}>
	).find((item) => item.assignment_key === "chat_default");
	expect(current, "the suite seeds a default Chat model").toBeDefined();
	previousChatProfileId = current!.profile_id;

	const fingerprint = createHash("sha256")
		.update(
			JSON.stringify({
				endpoint: FIXTURE_ENDPOINT,
				model: FIXTURE_VISION_MODEL,
				provider: "openai_compatible",
			}),
		)
		.digest("hex");
	const response = await api.post("/api/admin/ai/profiles", {
		data: {
			name: `Knowledge E2E Vision ${UNIQUE}`,
			connection_id: connectionId,
			model: FIXTURE_VISION_MODEL,
			enabled_for_chat: true,
			capabilities: { image_input: true, source: "manual", fingerprint },
		},
	});
	await expectApiStatus(response, "create fixture vision profile");
	const profile = (await response.json()) as { id: string };
	fixtureVisionProfileId = profile.id;
	await setChatDefault(api, profile.id);
}

async function restoreVision(api: AuthedApi) {
	if (!fixtureVisionProfileId || !previousChatProfileId) return;
	await setChatDefault(api, previousChatProfileId);
	const response = await api.delete(
		`/api/admin/ai/profiles/${fixtureVisionProfileId}`,
	);
	await expectApiStatus(response, "delete fixture vision profile");
	fixtureVisionProfileId = null;
}

async function restoreEmbeddings(api: AuthedApi, previous: EmbeddingConfig) {
	if (previous.is_configured && previous.connection_id) {
		const response = await api.post("/api/admin/llm/embedding-config", {
			data: {
				connection_id: previous.connection_id,
				model: previous.model,
				confirm_reindex: true,
			},
		});
		await expectApiStatus(response, "restore embedding config");
		return;
	}

	const response = await api.delete("/api/admin/llm/embedding-config");
	expect(
		[204, 404],
		`clear embedding config: ${response.status()} ${await response.text()}`,
	).toContain(response.status());
}

async function deleteFixtureConnection(api: AuthedApi) {
	if (!fixtureConnectionId) return;
	const response = await api.delete(
		`/api/admin/ai/connections/${fixtureConnectionId}`,
	);
	expect(
		[204, 404],
		`delete fixture embedding connection: ${response.status()} ${await response.text()}`,
	).toContain(response.status());
	fixtureConnectionId = null;
}

async function deleteCreatedDocument(api: AuthedApi) {
	if (!createdDocument) return;
	const response = await api.delete(
		`/api/knowledge-sources/${encodeURIComponent(createdDocument.namespace)}/documents/${createdDocument.id}`,
	);
	expect(
		[200, 204, 404],
		`delete knowledge document fixture: ${response.status()} ${await response.text()}`,
	).toContain(response.status());
	createdDocument = null;
}

async function fillDocumentContent(page: Page, content: string) {
	const editor = page.getByRole("textbox", { name: "Document content" });
	await expect(editor).toBeVisible({ timeout: 10000 });
	// #1465: the editor controls must not consume the whole writing area at
	// the default 1280x720 viewport.
	const box = await editor.boundingBox();
	expect(box?.height ?? 0, "writing area height").toBeGreaterThanOrEqual(120);
	await editor.click();
	await page.keyboard.press(
		process.platform === "darwin" ? "Meta+A" : "Control+A",
	);
	await page.keyboard.insertText(content);
}

async function waitForKnowledgeDocumentCreate(page: Page, api: AuthedApi) {
	const response = await page.waitForResponse((response) => {
		const url = new URL(response.url());
		return (
			response.request().method() === "POST" &&
			url.pathname ===
				`/api/knowledge-sources/${encodeURIComponent(NAMESPACE)}/documents`
		);
	});
	if (!response.ok()) {
		expect(
			response.ok(),
			`create knowledge document: ${response.status()} ${await response.text()}`,
		).toBe(true);
	}
	// Read persisted data independently of the browser's response-body capture.
	const list = await api.get(
		`/api/knowledge-sources/${encodeURIComponent(NAMESPACE)}/documents`,
	);
	await expectApiStatus(list, "list created knowledge document");
	const records = (await list.json()) as Array<{ id: string; key: string }>;
	const record = records.find((item) => item.key === DOCUMENT_KEY);
	expect(record, "created document exists in owned namespace").toBeDefined();
	const stored = await api.get(
		`/api/knowledge-sources/${encodeURIComponent(NAMESPACE)}/documents/${record!.id}`,
	);
	await expectApiStatus(stored, "read persisted knowledge document");
	createdDocument = (await stored.json()) as KnowledgeDocument;
	expect(createdDocument).toMatchObject({
		namespace: NAMESPACE,
		key: DOCUMENT_KEY,
		organization_id: null,
	});
	// Rich-text editing serializes paragraph spacing; compare the saved words.
	expect(createdDocument.content.replace(/\s+/g, " ").trim()).toContain(
		DOCUMENT_CONTENT.replace(/\s+/g, " ").trim(),
	);
	expect(createdDocument.content).toMatch(
		/!\[settings\.png\]\(attachment:[a-f0-9-]+\)/,
	);
}

test.describe("Knowledge acceptance", () => {
	test("admin finds an uploaded screenshot by its description and opens it in the guide", async ({
		api,
		page,
	}) => {
		const previousEmbedding = await readEmbeddingConfig(api);

		try {
			const connectionId = await createFixtureEmbeddingConnection(api);
			await configureEmbeddings(api, connectionId);
			await configureVision(api, connectionId);

			await page.goto("/knowledge");
			await expect(
				page.getByRole("heading", { name: "Knowledge" }),
			).toBeVisible({ timeout: 15000 });

			await page
				.getByRole("button", { name: "Add Document" })
				.last()
				.click();
			const drawer = page.getByRole("region", {
				name: "New Document",
				exact: true,
			});
			await expect(drawer).toBeVisible({ timeout: 10000 });
			// A new document starts in the caller's own organization; a global
			// document is an explicit choice.
			await drawer
				.getByRole("combobox", { name: "Organization scope" })
				.click();
			await page.getByRole("option", { name: /^Global/ }).click();
			await expect(
				drawer.getByRole("combobox", { name: "Organization scope" }),
			).toHaveText(/Global/);
			await drawer.getByLabel("Namespace").fill(NAMESPACE);
			await drawer.getByLabel("Key (optional)").fill(DOCUMENT_KEY);
			await fillDocumentContent(page, DOCUMENT_CONTENT);
			const fileChooser = page.waitForEvent("filechooser");
			await drawer.getByRole("button", { name: "Add Images" }).click();
			await (
				await fileChooser
			).setFiles({
				name: SCREENSHOT,
				mimeType: "image/png",
				buffer: PNG,
			});
			await expect(
				drawer.getByRole("img", { name: SCREENSHOT }),
			).toBeVisible();
			const createResponse = waitForKnowledgeDocumentCreate(page, api);
			await drawer.getByRole("button", { name: "Save" }).click();
			await createResponse;
			await expect(drawer).toBeHidden({ timeout: 10000 });

			await page
				.getByRole("textbox", { name: "Search documents" })
				.fill(CAPTION_QUERY);
			await expect(
				page.getByRole("button", { name: DOCUMENT_KEY, exact: true }),
			).toBeVisible({
				timeout: 10000,
			});

			await page
				.getByRole("button", { name: DOCUMENT_KEY, exact: true })
				.click();
			const readDrawer = page.getByRole("region", {
				name: DOCUMENT_KEY,
				exact: true,
			});
			await expect(readDrawer).toBeVisible({ timeout: 10000 });
			await expect(
				readDrawer.getByRole("textbox", { name: "Document content" }),
			).toContainText(SENTINEL);
			const screenshot = readDrawer.getByRole("img", {
				name: SCREENSHOT,
			});
			await expect(screenshot).toBeVisible();
			await expect
				.poll(() =>
					screenshot.evaluate(
						(element: HTMLImageElement) => element.naturalWidth,
					),
				)
				.toBe(12);
			await readDrawer.getByRole("button", { name: "Cancel" }).click();
			await expect(readDrawer).toBeHidden({ timeout: 10000 });

			await page
				.getByRole("button", {
					name: `More actions for ${DOCUMENT_KEY}`,
				})
				.click();
			await page.getByRole("menuitem", { name: "Delete" }).click();
			const deleteDialog = page.getByRole("alertdialog", {
				name: "Delete Document?",
			});
			await expect(deleteDialog).toBeVisible();
			await deleteDialog.getByRole("button", { name: "Delete" }).click();
			await expect(deleteDialog).toBeHidden({ timeout: 10000 });

			await page.reload();
			await page
				.getByRole("textbox", { name: "Search documents" })
				.fill(CAPTION_QUERY);
			await expect(
				page.getByRole("button", { name: DOCUMENT_KEY, exact: true }),
			).toBeHidden({
				timeout: 10000,
			});
			const deletedRead = await api.get(
				`/api/knowledge-sources/${encodeURIComponent(NAMESPACE)}/documents/${createdDocument?.id}`,
			);
			expect(
				[404],
				`knowledge document should be deleted: ${deletedRead.status()} ${await deletedRead.text()}`,
			).toContain(deletedRead.status());
			createdDocument = null;
		} finally {
			await deleteCreatedDocument(api);
			await restoreVision(api);
			await restoreEmbeddings(api, previousEmbedding);
			await deleteFixtureConnection(api);
		}
	});
});
