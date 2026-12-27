import { renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
	readFile: vi.fn(),
	toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("@/services/fileService", () => ({
	fileService: { readFile: mocks.readFile },
}));
vi.mock("sonner", () => ({ toast: mocks.toast }));

import { useEditorStore } from "@/stores/editorStore";
import { useOpenWorkflowSource } from "./useOpenWorkflowSource";

const initialEditor = useEditorStore.getState();

beforeEach(() => {
	vi.clearAllMocks();
	useEditorStore.setState(initialEditor, true);
});

describe("useOpenWorkflowSource", () => {
	it("opens the source in the editor with the run panel showing", async () => {
		mocks.readFile.mockResolvedValue({
			content: "print('hi')",
			encoding: "utf-8",
			etag: "etag-1",
		});
		const { result } = renderHook(() => useOpenWorkflowSource());

		await result.current("workflows/billing/sync.py");

		const editor = useEditorStore.getState();
		expect(editor.isOpen).toBe(true);
		expect(editor.sidebarPanel).toBe("run");
		expect(editor.tabs).toHaveLength(1);
		expect(editor.tabs[0]).toMatchObject({
			file: {
				name: "sync.py",
				path: "workflows/billing/sync.py",
				extension: "py",
			},
			content: "print('hi')",
			etag: "etag-1",
		});
		expect(mocks.toast.success).toHaveBeenCalledWith("Opened in editor");
	});

	it("reports a workflow without a source file", async () => {
		const { result } = renderHook(() => useOpenWorkflowSource());

		await result.current(null);

		expect(mocks.readFile).not.toHaveBeenCalled();
		expect(mocks.toast.error).toHaveBeenCalledWith(
			"Cannot open in editor: source file not found",
		);
	});

	it("leaves the editor closed when the file cannot be read", async () => {
		vi.spyOn(console, "error").mockImplementation(() => {});
		mocks.readFile.mockRejectedValue(new Error("gone"));
		const { result } = renderHook(() => useOpenWorkflowSource());

		await result.current("workflows/sync.py");

		expect(useEditorStore.getState().isOpen).toBe(false);
		expect(mocks.toast.error).toHaveBeenCalledWith(
			"Failed to open file in editor",
		);
	});
});
