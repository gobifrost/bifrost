import { afterEach, expect, it, vi } from "vitest";
import { useEditorStore } from "./editorStore";
import { fileService } from "@/services/fileService";

afterEach(() => {
	vi.restoreAllMocks();
	useEditorStore.setState({ pendingWorkflowConflict: null });
});

it.each([
	["use_existing" as const, { run: "wf-1", sync: "wf-2" }],
	["generate_new" as const, undefined],
])("re-saves the pending draft for %s", async (action, forceIds) => {
	useEditorStore.setState({
		pendingWorkflowConflict: {
			conflicts: [
				{
					name: "Run",
					function_name: "run",
					existing_id: "wf-1",
					file_path: "synthetic.py",
				},
				{
					name: "Sync",
					function_name: "sync",
					existing_id: "wf-2",
					file_path: "synthetic.py",
				},
			],
			filePath: "synthetic.py",
			content: "retained draft",
			encoding: "utf-8",
			etag: "etag-1",
			tabIndex: 0,
		},
	});
	const saved = {
		path: "synthetic.py",
		content: "retained draft",
		encoding: "utf-8",
		size: 14,
		etag: "etag-2",
		modified: "2026-12-24T00:00:00Z",
	};
	const write = vi
		.spyOn(fileService, "writeFile")
		.mockResolvedValue(
			saved as Awaited<ReturnType<typeof fileService.writeFile>>,
		);

	await expect(
		useEditorStore.getState().resolveWorkflowIdConflict(action),
	).resolves.toBe(saved);
	expect(write).toHaveBeenCalledOnce();
	const [path, content, encoding, etag, index, sentIds] =
		write.mock.calls[0]!;
	expect([path, content, encoding, etag, index]).toEqual([
		"synthetic.py",
		"retained draft",
		"utf-8",
		"etag-1",
		true,
	]);
	expect(sentIds).toEqual(forceIds);
	expect(useEditorStore.getState().pendingWorkflowConflict).toBeNull();
});
