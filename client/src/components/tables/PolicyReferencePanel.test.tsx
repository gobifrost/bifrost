/**
 * Component tests for PolicyReferencePanel.
 *
 * The panel is now a self-contained wrapper around the shared `<HelpSlideout>`:
 * it owns the help-icon trigger and the right-side sheet that documents the
 * policy AST. Each test renders the component and clicks the trigger (labelled
 * "Policy reference") to open the sheet before asserting body content.
 *
 * Coverage:
 *   - All four legacy reference sections render when open
 *   - Worked examples block renders >= 16 patterns and includes the
 *     canonical names (admin_bypass, manager_reads_reports, ...)
 *   - Each example exposes a named Copy button; confirmed clipboard writes
 *     show "Copied!" and reset. Clipboard rejection/payload coverage lives
 *     in PolicyExampleBlock.test.tsx.
 *   - Footguns section is present with at least 5 entries.
 *
 * Examples are rendered through `CodeEditor` (the Monaco wrapper) so mock
 * `@monaco-editor/react` to a textarea labelled by its `path` prop — matching
 * the pattern in PolicyEditor.test.tsx / TableDialog.test.tsx.
 */

import { describe, it, expect, vi } from "vitest";
import {
	renderWithProviders,
	screen,
	within,
	waitFor,
	fireEvent,
	act,
} from "@/test-utils";

vi.mock("@monaco-editor/react", () => ({
	default: ({
		value,
		onChange,
		path,
	}: {
		value?: string;
		onChange?: (v: string | undefined) => void;
		path?: string;
	}) => (
		<textarea
			aria-label={path ?? "monaco-editor"}
			value={value ?? ""}
			onChange={(e) => onChange?.(e.target.value)}
		/>
	),
}));

vi.mock("@/contexts/ThemeContext", () => ({
	useTheme: () => ({ theme: "light" }),
}));

import { PolicyReferencePanel } from "./PolicyReferencePanel";

/**
 * Render the panel and open its sheet by clicking the help-icon trigger.
 * Returns the testing-library result for the caller.
 */
function renderAndOpen() {
	const result = renderWithProviders(<PolicyReferencePanel />);
	const triggers = screen.getAllByRole("button", {
		name: /policy reference/i,
	});
	// The trigger is the first button labelled "Policy reference"; the sheet's
	// SheetTitle is also accessible by that name once open, but the trigger is
	// always rendered first in the DOM.
	fireEvent.click(triggers[0]!);
	return result;
}

describe("PolicyReferencePanel — reference sections", () => {
	it("renders USER fields, Authorities, ROW fields, Functions, and Operators when open", () => {
		renderAndOpen();
		expect(
			screen.getByRole("heading", { name: /USER fields/i }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("heading", { name: /Authorities/i }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("heading", { name: /ROW fields/i }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("heading", { name: /Functions/i }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("heading", { name: /Operators/i }),
		).toBeInTheDocument();
	});

	it("distinguishes the Platform Admin role fact from Platform Admin Access", () => {
		renderAndOpen();
		expect(
			screen.getByText(
				"Boolean. True when the user holds the Platform Admin role.",
			),
		).toBeInTheDocument();
		expect(screen.getByText("Platform Admin Access")).toBeInTheDocument();
		expect(screen.getByText(/^Expression.*Full workflow executions/)).toBeInTheDocument();
	});

	it("explains how to restrict workflow writes to the owning Solution", () => {
		renderAndOpen();
		expect(screen.getByText(/Turn off Allow Inbound Access/)).toBeInTheDocument();
		expect(
			screen.getByRole("heading", { name: "workflow_writes" }),
		).toBeInTheDocument();
	});

	it("does not render body content until the trigger is clicked", () => {
		renderWithProviders(<PolicyReferencePanel />);
		expect(
			screen.queryByRole("heading", { name: /USER fields/i }),
		).not.toBeInTheDocument();
	});
});

describe("PolicyReferencePanel — worked examples", () => {
	it("renders at least 16 example headings", () => {
		renderAndOpen();
		const exampleHeadings = screen.getAllByRole("heading", { level: 5 });
		expect(exampleHeadings.length).toBeGreaterThanOrEqual(16);
	});

	it("includes the canonical example names", () => {
		renderAndOpen();
		expect(
			screen.getByRole("heading", { level: 5, name: "admin_bypass" }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("heading", {
				level: 5,
				name: "manager_reads_reports",
			}),
		).toBeInTheDocument();
		expect(
			screen.getByRole("heading", { level: 5, name: "own_row" }),
		).toBeInTheDocument();
		expect(
			screen.getByRole("heading", {
				level: 5,
				name: "provider_read",
			}),
		).toBeInTheDocument();
	});

	it("renders a Copy button for each example", () => {
		renderAndOpen();
		const exampleHeadings = screen.getAllByRole("heading", { level: 5 });
		const copyButtons = screen.getAllByRole("button", { name: /^copy /i });
		expect(copyButtons.length).toBe(exampleHeadings.length);
	});

	it("wraps each example with the {policies: [...]} document (YAML by default) so paste-into-fresh works", async () => {
		// Examples default to YAML now (matching the editor's default tab) and
		// expose a JSON/YAML toggle. Each must be a parseable TablePolicies
		// document so users can copy → paste without hand-editing the wrapper.
		//
		// Examples render through CodeEditor (mocked to a textarea labelled
		// `example-<idx>.<format>`). The default editors are `.yaml`.
		const yaml = await import("js-yaml");
		renderAndOpen();
		const headings = screen.getAllByRole("heading", { level: 5 });
		const editors = screen.getAllByLabelText(/^example-\d+\.yaml$/);
		expect(editors.length).toBe(headings.length);
		for (let i = 0; i < headings.length; i++) {
			const heading = headings[i]!;
			const editor = screen.getByLabelText(
				`example-${i}.yaml`,
			) as HTMLTextAreaElement;
			const parsed = yaml.load(editor.value) as {
				policies: { name: string }[];
			};
			expect(parsed).toHaveProperty("policies");
			expect(Array.isArray(parsed.policies)).toBe(true);
			expect(parsed.policies.length).toBeGreaterThan(0);
			expect(parsed.policies[0].name).toBe(heading.textContent);
		}
	});

	it("toggles an example to JSON", async () => {
		const { default: userEvent } = await import(
			"@testing-library/user-event"
		);
		const user = userEvent.setup();
		renderAndOpen();
		// Each example starts as YAML; clicking its JSON toggle swaps the editor.
		expect(screen.getByLabelText("example-0.yaml")).toBeInTheDocument();
		const jsonToggles = screen.getAllByRole("button", { name: /^json$/i });
		await user.click(jsonToggles[0]!);
		expect(screen.getByLabelText("example-0.json")).toBeInTheDocument();
	});

	it("flips Copy button to Copied! on click and resets", async () => {
		// Stub clipboard so the click handler doesn't throw in jsdom. We don't
		// assert the call payload — only the visible state transition.
		const writeText = vi.fn().mockResolvedValue(undefined);
		Object.defineProperty(navigator, "clipboard", {
			configurable: true,
			value: { writeText },
		});

		// Radix's Sheet portal + jsdom pointer-events make userEvent.click
		// flaky here. fireEvent.click is sufficient for asserting the state
		// transition we care about. We use fake timers ONLY around the
		// 1500ms reset window so React Testing Library's async helpers
		// (findBy*, waitFor) keep working with real timers everywhere else.
		renderAndOpen();
		const firstCopy = screen.getAllByRole("button", {
			name: /^copy /i,
		})[0]!;

		vi.useFakeTimers({ shouldAdvanceTime: true });
		try {
			await act(async () => { fireEvent.click(firstCopy); });
			expect(firstCopy).toHaveTextContent("Copied!");
			act(() => {
				vi.advanceTimersByTime(2000);
			});
			await waitFor(() => expect(firstCopy).toHaveTextContent(/^Copy$/));
		} finally {
			vi.useRealTimers();
		}
	});
});

describe("PolicyReferencePanel — footguns", () => {
	it("renders the Footguns section with at least 5 entries", () => {
		renderAndOpen();
		const heading = screen.getByRole("heading", { name: /footguns/i });
		expect(heading).toBeInTheDocument();
		// The Footguns dl is the heading's next sibling; count <dt> entries.
		const section = heading.closest("section");
		expect(section).not.toBeNull();
		const titles = within(section!).getAllByRole("term");
		expect(titles.length).toBeGreaterThanOrEqual(5);
	});

	it("calls out the null-in-eq and not+is_null gotchas", () => {
		renderAndOpen();
		const heading = screen.getByRole("heading", { name: /footguns/i });
		const section = heading.closest("section")!;
		expect(
			within(section).getByText(/null in eq is invalid/i),
		).toBeInTheDocument();
		expect(
			within(section).getByText(/is set.*idiom/i),
		).toBeInTheDocument();
	});
});
