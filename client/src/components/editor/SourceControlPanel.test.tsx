import { beforeEach, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { renderWithProviders, screen } from "@/test-utils";
import { useEditorStore } from "@/stores/editorStore";
import { GitOpError } from "./runGitOperation";
import { SourceControlPanel } from "./SourceControlPanel";

const { runGitOp, cleanup } = vi.hoisted(() => ({
	runGitOp: vi.fn(),
	cleanup: vi.fn(),
}));

vi.mock("sonner", () => ({
	toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

vi.mock("./runGitOperation", async (importOriginal) => ({
	...(await importOriginal<typeof import("./runGitOperation")>()),
	runGitOp,
}));

vi.mock("@/hooks/useGitHub", () => {
	const operation = { mutateAsync: vi.fn() };
	const status = { initialized: true, configured: true, current_branch: "main" };
	const commits = {
		commits: [
			{
				sha: "abc1234",
				message: "Synthetic earlier commit",
				author: "Dev",
				timestamp: "2026-12-01T00:00:00Z",
				is_pushed: true,
			},
		],
		total_commits: 1,
		has_more: false,
	};
	return {
		useGitStatus: () => ({ data: status }),
		useGitCommits: () => ({ data: commits }),
		useFetch: () => operation,
		useCommit: () => operation,
		useSync: () => operation,
		useAbortMerge: () => operation,
		useDiscard: () => operation,
		useWorkingTreeChanges: () => operation,
		useResolveConflicts: () => operation,
		useFileDiff: () => operation,
		useCleanupOrphaned: () => ({ mutateAsync: cleanup }),
	};
});

const committed = {
	success: true,
	files_committed: 1,
	preflight: {
		valid: true,
		issues: [
			{
				path: "workflows/a.py",
				message: "Synthetic warning",
				severity: "warning",
				category: "lint",
				auto_fixable: false,
			},
		],
	},
};
const blocked = {
	success: false,
	files_committed: 0,
	preflight: {
		valid: false,
		issues: [
			{
				path: "workflows/gone.py",
				message: "Synthetic orphan",
				severity: "error",
				category: "orphan",
				auto_fixable: true,
			},
		],
	},
};

let commitResults: Array<() => Promise<unknown>>;
let tree: { path: string; change_type: string }[];
const terminalMessages = () =>
	useEditorStore
		.getState()
		.terminalOutput?.executions.flatMap((run) =>
			run.loggerOutput.map((log) => log.message),
		) ?? [];

beforeEach(() => {
	vi.clearAllMocks();
	useEditorStore.setState({
		sidebarPanel: "sourceControl",
		terminalOutput: null,
	});
	tree = [{ path: "workflows/a.py", change_type: "modified" }];
	commitResults = [];
	runGitOp.mockImplementation((_queue: unknown, type: string) => {
		if (type === "status")
			return Promise.resolve({
				changed_files: tree,
				conflicts: [],
				commits_ahead: 0,
				commits_behind: 0,
			});
		return commitResults.shift()!();
	});
});

const succeed = () => {
	tree = [];
	return Promise.resolve(committed);
};

async function commit(user: ReturnType<typeof renderWithProviders>["user"]) {
	await user.type(
		await screen.findByRole("textbox", { name: "Commit message" }),
		"Synthetic change",
	);
	await user.click(screen.getByRole("button", { name: "Commit changes" }));
}

it("finishes a commit by clearing the form and reloading changes", async () => {
	commitResults = [succeed];
	const { user } = renderWithProviders(<SourceControlPanel />);
	expect(screen.getByText("Synthetic earlier commit")).toBeInTheDocument();
	await commit(user);

	await waitFor(() =>
		expect(toast.success).toHaveBeenCalledWith("Committed 1 file(s)"),
	);
	await waitFor(() =>
		expect(terminalMessages()).toContain(
			"[Preflight] Commit succeeded with 1 warning(s)",
		),
	);
	expect(screen.queryByText("a.py")).not.toBeInTheDocument();
	expect(screen.queryByDisplayValue("Synthetic change")).toBeNull();
});

it("retries a blocked commit after cleaning up orphaned references", async () => {
	commitResults = [
		() => Promise.reject(new GitOpError("Preflight failed", blocked)),
		succeed,
	];
	cleanup.mockResolvedValue({ count: 1, cleaned: [] });
	const { user } = renderWithProviders(<SourceControlPanel />);
	await commit(user);
	expect(toast.success).not.toHaveBeenCalled();
	await user.click(
		await screen.findByRole("button", { name: "Clean up and retry" }),
	);

	await waitFor(() =>
		expect(toast.success).toHaveBeenCalledWith("Committed 1 file(s)"),
	);
	await waitFor(() =>
		expect(terminalMessages()).toContain(
			"[Preflight] Commit succeeded with 1 warning(s)",
		),
	);
	expect(cleanup).toHaveBeenCalledOnce();
	expect(screen.queryByText("a.py")).not.toBeInTheDocument();
	expect(screen.queryByDisplayValue("Synthetic change")).toBeNull();
});
