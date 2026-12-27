import { describe, expect, it } from "vitest";
import { fireEvent, renderWithProviders, screen } from "@/test-utils";
import { ChatSpecialistActivity } from "./ChatSpecialistActivity";

describe("ChatSpecialistActivity", () => {
	it("keeps a pending assignment inline and reports that the reply is outstanding", () => {
		renderWithProviders(
			<ChatSpecialistActivity
				activity={{ agent_id: "a", agent_name: "Reviewer", run_id: "r", status: "running" }}
				task="Check the ticket" result={null} canOpenRun={false}
			/>,
		);
		fireEvent.click(screen.getByRole("button", { name: "Reviewer running" }));
		expect(screen.getByText("Check the ticket")).toBeVisible();
		expect(screen.getByText("Waiting for a reply…")).toBeVisible();
		expect(screen.queryByRole("heading")).toBeNull();
	});

	it.each([
		[{ error: "Review interrupted", evidence: "private audit data" }, "Review interrupted"],
		[{}, "No result was recorded for this run."],
	])("shows the recorded error or missing result without other tool metadata", (result, description) => {
		renderWithProviders(
			<ChatSpecialistActivity
				activity={{ agent_id: "agent", agent_name: "Reviewer", run_id: "child", status: "failed" }}
				task={null}
				result={result}
				canOpenRun={false}
			/>,
		);
		fireEvent.click(screen.getByRole("button", { name: /reviewer failed/i }));
		expect(screen.getByText(description)).toBeVisible();
		expect(screen.queryByText("private audit data")).toBeNull();
		expect(screen.queryByText("Task")).toBeNull();
	});
});
