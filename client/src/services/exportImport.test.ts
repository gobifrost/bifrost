import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { authFetch } = vi.hoisted(() => ({ authFetch: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ authFetch }));

import {
	exportAll,
	exportEntities,
	importAll,
	importEntities,
} from "./exportImport";

const file = new File(["{}"], "export.json");

beforeEach(() => authFetch.mockReset());
afterEach(() => vi.restoreAllMocks());

describe("exports", () => {
	let downloads: { href: string; filename: string }[];

	beforeEach(() => {
		downloads = [];
		vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:export");
		vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
		vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
			function (this: HTMLAnchorElement) {
				downloads.push({ href: this.href, filename: this.download });
			},
		);
	});

	it("downloads selected entities under the server's file name", async () => {
		authFetch.mockResolvedValue(
			new Response("{}", {
				headers: {
					"Content-Disposition": 'attachment; filename="tables.json"',
				},
			}),
		);

		await exportEntities("tables", ["table-1"]);

		expect(authFetch).toHaveBeenCalledWith(
			"/api/export-import/export/tables",
			{ method: "POST", body: JSON.stringify({ ids: ["table-1"] }) },
		);
		expect(downloads).toEqual([
			{ href: "blob:export", filename: "tables.json" },
		]);
		expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:export");
	});

	it("uses a default file name when the server sends none", async () => {
		authFetch.mockImplementation(async () => new Response("{}"));

		await exportEntities("configs", ["config-1"]);
		await exportAll({ table_ids: ["table-1"] });

		expect(authFetch).toHaveBeenLastCalledWith(
			"/api/export-import/export/all",
			{
				method: "POST",
				body: JSON.stringify({ table_ids: ["table-1"] }),
			},
		);
		expect(downloads.map(({ filename }) => filename)).toEqual([
			"configs_export.json",
			"bifrost_export.zip",
		]);
	});

	it("reports the status when an export fails", async () => {
		authFetch.mockResolvedValue(
			new Response(null, { status: 403, statusText: "Forbidden" }),
		);

		await expect(exportAll({})).rejects.toThrow("Export failed: Forbidden");
		expect(downloads).toEqual([]);
	});
});

describe("imports", () => {
	const sentForm = () =>
		Object.fromEntries(authFetch.mock.calls[0]![1].body as FormData);

	it("posts one entity type with its options", async () => {
		const result = { entity_type: "tables", created: 1 };
		authFetch.mockResolvedValue(new Response(JSON.stringify(result)));

		await expect(
			importEntities("tables", file, {
				replaceExisting: true,
				sourceSecretKey: "source-key",
				targetOrganizationId: null,
			}),
		).resolves.toEqual(result);

		expect(authFetch.mock.calls[0]![0]).toBe(
			"/api/export-import/import/tables",
		);
		expect(sentForm()).toEqual({
			file: expect.any(File),
			replace_existing: "true",
			source_secret_key: "source-key",
			target_organization_id: "",
		});
	});

	it("returns the per-type results of a full import and omits unset options", async () => {
		const results = [{ entity_type: "tables", created: 1 }];
		authFetch.mockResolvedValue(new Response(JSON.stringify({ results })));

		await expect(
			importAll(file, { replaceExisting: false }),
		).resolves.toEqual(results);

		expect(authFetch.mock.calls[0]![0]).toBe(
			"/api/export-import/import/all",
		);
		expect(sentForm()).toEqual({
			file: expect.any(File),
			replace_existing: "false",
		});
	});

	it("shows the server's reason, or the status when there is none", async () => {
		authFetch
			.mockResolvedValueOnce(
				new Response(JSON.stringify({ detail: "Wrong secret key" }), {
					status: 400,
				}),
			)
			.mockResolvedValueOnce(
				new Response("oops", {
					status: 502,
					statusText: "Bad Gateway",
				}),
			);

		await expect(
			importEntities("configs", file, { replaceExisting: false }),
		).rejects.toThrow("Wrong secret key");
		await expect(
			importAll(file, { replaceExisting: false }),
		).rejects.toThrow("Bad Gateway");
	});
});
