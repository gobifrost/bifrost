import { StrictMode } from "react";
import { render } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ReadOnlyDiffEditor } from "./ReadOnlyDiffEditor";

const monaco = vi.hoisted(() => ({
	createDiffEditor: vi.fn(),
	createModel: vi.fn(),
	setModelLanguage: vi.fn(),
}));
vi.mock("monaco-editor", () => ({ editor: monaco }));
vi.mock("@/hooks/useBifrostMonacoTheme", () => ({
	useBifrostMonacoTheme: () => ({
		theme: "bifrost-light",
		options: { fontSize: 13 },
		beforeMount: vi.fn(),
		onMount: vi.fn(),
	}),
}));

function makeModel(value: string, language: string) {
	return {
		getValue: () => value,
		getLanguageId: () => language,
		setValue: vi.fn(),
		dispose: vi.fn(),
	};
}
type Models = {
	original: ReturnType<typeof makeModel>;
	modified: ReturnType<typeof makeModel>;
};

function makeEditor() {
	let models: Models | null = null;
	return {
		setModel: vi.fn((next: Models | null) => {
			models = next;
		}),
		getModel: () => models,
		updateOptions: vi.fn(),
		dispose: vi.fn(),
	};
}

const initial = {
	original: "remote",
	modified: "local",
	language: "python",
	sideBySide: false,
};

beforeEach(() => {
	vi.resetAllMocks();
	monaco.createModel.mockImplementation(makeModel);
	monaco.createDiffEditor.mockImplementation(makeEditor);
});

it("updates both existing models and the view options without replacing the editor", () => {
	const { rerender } = render(<ReadOnlyDiffEditor {...initial} />);
	const editor = monaco.createDiffEditor.mock.results[0].value as ReturnType<
		typeof makeEditor
	>;
	const models = editor.getModel()!;
	expect(monaco.createDiffEditor).toHaveBeenCalledWith(
		expect.any(HTMLDivElement),
		expect.objectContaining({
			theme: "bifrost-light",
			automaticLayout: true,
			readOnly: true,
		}),
	);
	expect(models.original.getValue()).toBe("remote");
	expect(models.modified.getValue()).toBe("local");
	expect(models.original.setValue).not.toHaveBeenCalled();
	expect(models.modified.setValue).not.toHaveBeenCalled();

	rerender(
		<ReadOnlyDiffEditor
			original="before"
			modified="after"
			language="json"
			sideBySide
		/>,
	);

	expect(monaco.createDiffEditor).toHaveBeenCalledTimes(1);
	expect(editor.setModel).toHaveBeenCalledTimes(1);
	expect(models.original.setValue).toHaveBeenCalledWith("before");
	expect(models.modified.setValue).toHaveBeenCalledWith("after");
	expect(monaco.setModelLanguage).toHaveBeenCalledWith(
		models.original,
		"json",
	);
	expect(monaco.setModelLanguage).toHaveBeenCalledWith(
		models.modified,
		"json",
	);
	expect(editor.updateOptions).toHaveBeenLastCalledWith(
		expect.objectContaining({ renderSideBySide: true }),
	);
});

it("detaches and disposes each editor before disposing its own models under Strict Mode", () => {
	const { unmount } = render(
		<StrictMode>
			<ReadOnlyDiffEditor {...initial} />
		</StrictMode>,
	);
	unmount();

	expect(monaco.createDiffEditor).toHaveBeenCalledTimes(2);
	expect(monaco.createModel).toHaveBeenCalledTimes(4);
	for (const result of monaco.createDiffEditor.mock.results) {
		const editor = result.value as ReturnType<typeof makeEditor>;
		const models = editor.setModel.mock.calls[0][0]!;
		expect(editor.setModel).toHaveBeenLastCalledWith(null);
		expect(editor.dispose).toHaveBeenCalledTimes(1);
		expect(editor.setModel.mock.invocationCallOrder[1]).toBeLessThan(
			editor.dispose.mock.invocationCallOrder[0],
		);
		for (const model of [models.original, models.modified]) {
			expect(model.dispose).toHaveBeenCalledTimes(1);
			expect(editor.dispose.mock.invocationCallOrder[0]).toBeLessThan(
				model.dispose.mock.invocationCallOrder[0],
			);
		}
	}
});
