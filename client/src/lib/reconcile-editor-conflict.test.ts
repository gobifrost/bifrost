import { beforeEach, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api-error";
import { fileService, type FileContentResponse } from "@/services/fileService";
import { useEditorStore, type EditorTab } from "@/stores/editorStore";
import { reconcileActiveEditorConflict } from "./reconcile-editor-conflict";

vi.mock("@/services/fileService", () => ({
	fileService: { readFile: vi.fn() },
}));

const modified = "2026-12-01T00:00:00Z";
const saved: EditorTab = {
	file: { path: "script.txt", name: "script.txt", type: "file", modified },
	content: "original",
	encoding: "utf-8",
	etag: "v1",
	unsavedChanges: false,
};

beforeEach(() => {
	vi.resetAllMocks();
	useEditorStore.setState({ tabs: [saved], activeTabIndex: 0, isIndexing: false });
});

it("keeps edits and tabs opened after the focus read started", async () => {
	let complete!: (file: FileContentResponse) => void;
	vi.mocked(fileService.readFile).mockReturnValue(new Promise((resolve) => { complete = resolve; }));
	const refresh = reconcileActiveEditorConflict();
	const other = { ...saved, file: { ...saved.file, path: "other.txt" }, content: "other" };
	useEditorStore.setState({
		tabs: [{ ...saved, content: "my changes", unsavedChanges: true }, other],
		activeTabIndex: 1,
	});
	complete({
		path: saved.file.path, content: "new remote", etag: "v2", encoding: "utf-8",
		size: 10, modified, content_modified: false, needs_indexing: false,
	});
	await refresh;

	const { tabs, activeTabIndex } = useEditorStore.getState();
	expect(tabs[0]).toMatchObject({ content: "my changes", unsavedChanges: true, conflictReason: "content_changed" });
	expect(tabs[1]).toBe(other);
	expect(activeTabIndex).toBe(1);
});

it("uses the HTTP status when the focused file was deleted", async () => {
	vi.mocked(fileService.readFile).mockRejectedValue(new ApiError("File missing", 404));
	await reconcileActiveEditorConflict();
	expect(useEditorStore.getState().tabs[0].conflictReason).toBe("path_not_found");
});
