/**
 * App Code Editor Hook
 *
 * Manages the state for a code editor including:
 * - Source code state
 * - Unsaved changes tracking
 * - Error state
 *
 * Compilation happens server-side on save.
 */

import { useState, useCallback, useRef } from "react";
import type { CompilationError } from "./AppCodeEditor";

export interface AppCodeEditorState {
	/** Current source code */
	source: string;
	/** Compilation errors */
	errors: CompilationError[];
	/** Whether there are unsaved changes */
	hasUnsavedChanges: boolean;
	/** Whether compilation is in progress */
	isCompiling: boolean;
	/** Last save failure, separate from compilation diagnostics. */
	saveError: string | null;
}

export interface UseAppCodeEditorOptions {
	/** Initial source code */
	initialSource: string;
	/** Callback when save is triggered */
	onSave?: (source: string) => void | Promise<void>;
}

export interface UseAppCodeEditorResult {
	/** Current editor state */
	state: AppCodeEditorState;
	/** Update the source code */
	setSource: (source: string) => void;
	/** Load saved source into the editor without marking it dirty. */
	loadSource: (source: string) => void;
	/** Trigger an immediate save */
	save: () => Promise<void>;
}

/**
 * Hook for managing app code editor state
 *
 * Compilation now happens server-side on save. The editor only tracks
 * source changes and sends them to the server when saved.
 *
 * @example
 * ```tsx
 * const { state, setSource, save } = useAppCodeEditor({
 *   initialSource: 'return <div>Hello</div>;',
 *   onSave: async (source) => {
 *     await api.saveFile(fileId, source);
 *   }
 * });
 * ```
 */
export function useAppCodeEditor({
	initialSource,
	onSave,
}: UseAppCodeEditorOptions): UseAppCodeEditorResult {
	const [state, setState] = useState<AppCodeEditorState>(() => ({
		source: initialSource,
		errors: [],
		hasUnsavedChanges: false,
		isCompiling: false,
		saveError: null,
	}));

	const isSavingRef = useRef(false);

	// Update source code — just track changes, no compilation
	const setSource = useCallback((newSource: string) => {
		setState((prev) =>
			prev.source === newSource
				? prev
				: {
						...prev,
						source: newSource,
						hasUnsavedChanges: true,
					},
		);
	}, []);

	// Load saved source without flagging the buffer dirty.
	const loadSource = useCallback((source: string) => {
		setState({
			source,
			errors: [],
			hasUnsavedChanges: false,
			isCompiling: false,
			saveError: null,
		});
	}, []);

	// Save: send source to server (compilation happens server-side)
	const save = useCallback(async () => {
		if (isSavingRef.current) return;
		isSavingRef.current = true;

		setState((prev) => ({ ...prev, isCompiling: true, saveError: null }));

		try {
			await onSave?.(state.source);
			setState((prev) => ({
				...prev,
				hasUnsavedChanges: prev.source !== state.source,
				isCompiling: false,
				saveError: null,
			}));
		} catch (error) {
			setState((prev) => ({
				...prev,
				isCompiling: false,
				saveError:
					error instanceof Error ? error.message : "Save failed",
			}));
		} finally {
			isSavingRef.current = false;
		}
	}, [state.source, onSave]);

	return {
		state,
		setSource,
		loadSource,
		save,
	};
}
