import { useEffect, useCallback } from "react";
import { reconcileActiveEditorConflict } from "@/lib/reconcile-editor-conflict";

/**
 * Hook that handles window focus events to reconcile the active editor tab.
 * When the window regains focus:
 * - Checks the active file for conflicts without restoring stale tab state
 */
export function useWindowFocusRefresh() {
	// Handle window focus event
	const handleFocus = useCallback(async () => {
		await reconcileActiveEditorConflict();
	}, []);

	// Set up window focus listener
	useEffect(() => {
		window.addEventListener("focus", handleFocus);
		return () => window.removeEventListener("focus", handleFocus);
	}, [handleFocus]);
}
