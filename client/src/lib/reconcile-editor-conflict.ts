import { fileService } from "@/services/fileService";
import { useEditorStore } from "@/stores/editorStore";

/** Reconcile one tab after a focus read without reviving a stale tab snapshot. */
export async function reconcileActiveEditorConflict(): Promise<void> {
	const before = useEditorStore.getState();
	const tab = before.tabs[before.activeTabIndex];
	if (!tab || !tab.etag || tab.saveState === "conflict" || tab.saveState === "saving" || before.isIndexing) return;
	const path = tab.file.path;
	const etag = tab.etag;
	try {
		const serverFile = await fileService.readFile(path);
		const current = useEditorStore.getState();
		const index = current.tabs.findIndex((candidate) => candidate.file.path === path);
		const fresh = current.tabs[index];
		if (index < 0 || !fresh || fresh.etag !== etag || serverFile.etag === etag) return;
		if (fresh.unsavedChanges) {
			useEditorStore.getState().setConflictState(index, "content_changed");
			return;
		}
		const tabs = [...current.tabs];
		tabs[index] = { ...fresh, content: serverFile.content, etag: serverFile.etag, encoding: serverFile.encoding as "utf-8" | "base64" };
		useEditorStore.setState({ tabs });
	} catch (error: unknown) {
		if (error instanceof Error && error.message.includes("404")) {
			const current = useEditorStore.getState();
			const index = current.tabs.findIndex((candidate) => candidate.file.path === path && candidate.etag === etag);
			if (index >= 0) useEditorStore.getState().setConflictState(index, "path_not_found");
		}
	}
}
