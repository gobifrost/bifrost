import { authFetch } from "@/lib/api-client";

export type EntityType = "knowledge" | "tables" | "configs" | "integrations";

export interface ImportOptions {
	sourceSecretKey?: string;
	replaceExisting: boolean;
	targetOrganizationId?: string | null; // undefined=from file, null=Global, string=org UUID
}

interface ImportResultItem {
	name: string;
	status: "created" | "updated" | "skipped" | "error";
	error?: string;
}

export interface ImportResult {
	entity_type: string;
	created: number;
	updated: number;
	skipped: number;
	errors: number;
	warnings: string[];
	details: ImportResultItem[];
}

async function downloadExport(
	path: string,
	body: object,
	fallbackFilename: string,
): Promise<void> {
	const response = await authFetch(path, {
		method: "POST",
		body: JSON.stringify(body),
	});

	if (!response.ok) {
		throw new Error(`Export failed: ${response.statusText}`);
	}

	const blob = await response.blob();
	const disposition = response.headers.get("Content-Disposition");
	const filename =
		disposition?.match(/filename="(.+)"/)?.[1] || fallbackFilename;

	const url = URL.createObjectURL(blob);
	const a = document.createElement("a");
	a.href = url;
	a.download = filename;
	a.click();
	URL.revokeObjectURL(url);
}

export async function exportEntities(
	type: EntityType,
	ids: string[],
): Promise<void> {
	await downloadExport(
		`/api/export-import/export/${type}`,
		{ ids },
		`${type}_export.json`,
	);
}

export async function exportAll(ids: {
	knowledge_ids?: string[];
	table_ids?: string[];
	config_ids?: string[];
	integration_ids?: string[];
}): Promise<void> {
	await downloadExport(
		"/api/export-import/export/all",
		ids,
		"bifrost_export.zip",
	);
}

async function postImport<T>(
	path: string,
	file: File,
	options: ImportOptions,
): Promise<T> {
	const formData = new FormData();
	formData.append("file", file);
	formData.append("replace_existing", String(options.replaceExisting));
	if (options.sourceSecretKey) {
		formData.append("source_secret_key", options.sourceSecretKey);
	}
	if (options.targetOrganizationId !== undefined) {
		formData.append(
			"target_organization_id",
			options.targetOrganizationId ?? "",
		);
	}

	const response = await authFetch(path, {
		method: "POST",
		body: formData,
	});

	if (!response.ok) {
		const error = await response
			.json()
			.catch(() => ({ detail: response.statusText }));
		throw new Error(error.detail || "Import failed");
	}

	return response.json();
}

export async function importEntities(
	type: EntityType,
	file: File,
	options: ImportOptions,
): Promise<ImportResult> {
	return postImport<ImportResult>(
		`/api/export-import/import/${type}`,
		file,
		options,
	);
}

export async function importAll(
	file: File,
	options: ImportOptions,
): Promise<ImportResult[]> {
	const data = await postImport<{ results: ImportResult[] }>(
		"/api/export-import/import/all",
		file,
		options,
	);
	return data.results;
}
