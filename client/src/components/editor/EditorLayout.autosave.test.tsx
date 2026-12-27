/**
 * The editor saves each change once. Two savers send the same expected version,
 * so the second one is refused and shown as a conflict that never happened.
 */

import { act } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { renderWithProviders } from "@/test-utils";
import { fileService } from "@/services/fileService";
import { useEditorStore } from "@/stores/editorStore";
import { EditorLayout } from "./EditorLayout";

vi.mock("@/services/fileService", () => ({
	fileService: { writeFile: vi.fn() },
	FileConflictError: class extends Error {},
}));
vi.mock("@/hooks/useMediaQuery", () => ({ useMediaQuery: () => true }));
vi.mock("@/hooks/useWindowFocusRefresh", () => ({
	useWindowFocusRefresh: vi.fn(),
}));
vi.mock("@/hooks/useWorkflows", () => ({
	useReloadWorkflowFile: () => ({ mutate: vi.fn() }),
}));
vi.mock("@/contexts/KeyboardContext", () => ({ useCmdCtrlShortcut: vi.fn() }));
vi.mock("@/contexts/ThemeContext", () => ({
	useTheme: () => ({ theme: "light" }),
}));
vi.mock("@monaco-editor/react", () => ({ default: () => null }));
vi.mock("@/lib/monaco-setup", () => ({
	initializeMonaco: vi.fn(),
	setCurrentFilePath: vi.fn(),
}));
vi.mock("./RegisterWorkflowDialog", () => ({
	RegisterWorkflowDialog: () => null,
}));
vi.mock("./StatusBar", () => ({ StatusBar: () => null }));
vi.mock("./FileTabs", () => ({ FileTabs: () => null }));
vi.mock("./RunPanel", () => ({ RunPanel: () => null }));
vi.mock("./SearchPanel", () => ({ SearchPanel: () => null }));
vi.mock("./PackagePanel", () => ({ PackagePanel: () => null }));
vi.mock("./SourceControlPanel", () => ({ SourceControlPanel: () => null }));
vi.mock("./TerminalPanel", () => ({ TerminalPanel: () => null }));
vi.mock("@/components/file-tree", () => ({ WorkspaceFileTree: () => null }));

beforeEach(() => {
	vi.useFakeTimers();
	vi.mocked(fileService.writeFile).mockReset().mockResolvedValue({
		etag: "version-2",
	} as Awaited<ReturnType<typeof fileService.writeFile>>);
});

afterEach(() => {
	useEditorStore.setState({ tabs: [], activeTabIndex: -1 });
	vi.useRealTimers();
});

it("saves an edit once", async () => {
	renderWithProviders(<EditorLayout />);
	act(() => {
		useEditorStore.getState().openFileInTab(
			{ name: "notes.md", path: "notes.md", type: "file", size: 5 } as never,
			"first",
			"utf-8",
			"version-1",
		);
	});

	act(() => useEditorStore.getState().setFileContent("second"));
	await act(() => vi.advanceTimersByTimeAsync(5_000));

	expect(fileService.writeFile).toHaveBeenCalledExactlyOnceWith(
		"notes.md",
		"second",
		"utf-8",
		"version-1",
		false,
	);
});
