import { fileService } from "@/services/fileService";
import { useEditorStore } from "@/stores/editorStore";
import { ApiError } from "@/lib/api-error";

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
		if (!fresh || fresh.etag !== etag || serverFile.etag === etag ||
			current.isIndexing || fresh.saveState === "saving" || fresh.saveState === "conflict") return;
		if (fresh.unsavedChanges) {
			current.setConflictState(index, "content_changed");
			return;
		}
		const tabs = [...current.tabs];
		tabs[index] = { ...fresh, content: serverFile.content, etag: serverFile.etag, encoding: serverFile.encoding as "utf-8" | "base64" };
		useEditorStore.setState({ tabs });
	} catch (error: unknown) {
		if (error instanceof ApiError && error.statusCode === 404) {
			const current = useEditorStore.getState();
			const index = current.tabs.findIndex((candidate) => candidate.file.path === path && candidate.etag === etag);
			const fresh = current.tabs[index];
			if (fresh && fresh.saveState !== "saving" && !current.isIndexing) {
				current.setConflictState(index, "path_not_found");
			}
		}
	}
}
