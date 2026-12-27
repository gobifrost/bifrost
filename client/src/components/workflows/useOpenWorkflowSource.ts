import { toast } from "sonner";
import { fileService } from "@/services/fileService";
import { useEditorStore } from "@/stores/editorStore";

/**
 * Open a workflow's source file in the editor, with the run panel showing.
 * Failures surface as a toast, so the returned function never rejects.
 */
export function useOpenWorkflowSource() {
	const openFileInTab = useEditorStore((state) => state.openFileInTab);
	const openEditor = useEditorStore((state) => state.openEditor);
	const setSidebarPanel = useEditorStore((state) => state.setSidebarPanel);

	return async (relativeFilePath: string | null | undefined) => {
		if (!relativeFilePath) {
			toast.error("Cannot open in editor: source file not found");
			return;
		}

		try {
			const fileResponse = await fileService.readFile(relativeFilePath);
			const fileName =
				relativeFilePath.split("/").pop() || relativeFilePath;

			openEditor();
			openFileInTab(
				{
					name: fileName,
					path: relativeFilePath,
					type: "file",
					size: 0,
					extension: fileName.includes(".")
						? fileName.split(".").pop()!
						: null,
					modified: new Date().toISOString(),
					entity_type: null,
					entity_id: null,
				},
				fileResponse.content,
				fileResponse.encoding as "utf-8" | "base64",
				fileResponse.etag,
			);
			setSidebarPanel("run");
			toast.success("Opened in editor");
		} catch (error) {
			console.error("Failed to open in editor:", error);
			toast.error("Failed to open file in editor");
		}
	};
}
