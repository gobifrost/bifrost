import { useEffect, useEffectEvent, useRef } from "react";
import * as monaco from "monaco-editor";
import { useBifrostMonacoTheme } from "@/hooks/useBifrostMonacoTheme";

interface ReadOnlyDiffEditorProps {
	original: string;
	modified: string;
	language: string;
	sideBySide: boolean;
	scrollbar?: monaco.editor.IDiffEditorOptions["scrollbar"];
}

export function ReadOnlyDiffEditor({
	original,
	modified,
	language,
	sideBySide,
	scrollbar,
}: ReadOnlyDiffEditorProps) {
	const containerRef = useRef<HTMLDivElement>(null);
	const editorRef = useRef<monaco.editor.IStandaloneDiffEditor | null>(null);
	const appearance = useBifrostMonacoTheme();
	const options = {
		...appearance.options,
		renderSideBySide: sideBySide,
		...(scrollbar && { scrollbar }),
	};

	const mount = useEffectEvent((container: HTMLDivElement) => {
		appearance.beforeMount(monaco);
		const editor = monaco.editor.createDiffEditor(container, {
			...options,
			theme: appearance.theme,
			automaticLayout: true,
			readOnly: true,
			minimap: { enabled: false },
			scrollBeyondLastLine: false,
			wordWrap: "on",
			diffWordWrap: "on",
			lineNumbersMinChars: 3,
		});
		const originalModel = monaco.editor.createModel(original, language);
		const modifiedModel = monaco.editor.createModel(modified, language);
		editor.setModel({ original: originalModel, modified: modifiedModel });
		editorRef.current = editor;
		appearance.onMount(editor, monaco);

		return () => {
			editorRef.current = null;
			// Detach both models and cancel diff work before disposing their text.
			editor.setModel(null);
			editor.dispose();
			originalModel.dispose();
			modifiedModel.dispose();
		};
	});

	useEffect(() => {
		const container = containerRef.current;
		if (!container) return;
		return mount(container);
	}, []);

	useEffect(() => {
		const models = editorRef.current?.getModel();
		if (!models) return;
		for (const [model, value] of [
			[models.original, original],
			[models.modified, modified],
		] as const) {
			if (model.getLanguageId() !== language) {
				monaco.editor.setModelLanguage(model, language);
			}
			if (model.getValue() !== value) model.setValue(value);
		}
	}, [original, modified, language]);

	useEffect(() => {
		editorRef.current?.updateOptions(options);
	});

	return <div ref={containerRef} className="size-full" />;
}
