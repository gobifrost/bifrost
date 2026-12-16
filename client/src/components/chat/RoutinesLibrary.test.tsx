import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen, waitFor } from "@/test-utils";
import { RoutinesLibrary } from "./RoutinesLibrary";

const { load, submit } = vi.hoisted(() => ({ load: vi.fn(), submit: vi.fn() }));
vi.mock("@/lib/api-client", () => ({
	$api: {
		useQuery: load,
		useMutation: (method: string, path: string) => ({
			mutateAsync: (input: unknown) => submit(method, path, input),
		}),
	},
}));

vi.mock("@/hooks/useAgents", () => ({
	useAgents: () => ({
		data: [
			{ id: "pilot", name: "Briefing Agent", channels: ["chat"] },
			{ id: "other", name: "Not in Chat", channels: ["api"] },
		],
	}),
}));

const routine = {
	id: "routine",
	conversation_id: "chat",
	name: "Reflection",
	instructions: "Ask about last week",
	cadence: "friday",
	timezone: "America/New_York",
	local_time: "15:00",
	next_run_at: null,
};

describe("Chat routines", () => {
	beforeEach(() => {
		submit.mockReset();
		load.mockReturnValue({
			data: { can_schedule: true, limit: 5, routines: [] },
			refetch: vi.fn(),
		});
	});
	it("starts with a weekly example and submits only the approved definition", async () => {
		const { user } = renderWithProviders(
			<RoutinesLibrary onOpenChat={vi.fn()} />,
		);
		await user.click(
			screen.getByRole("button", { name: "Use This Example" }),
		);
		const name = screen.getByLabelText("Name");
		await user.clear(name);
		const save = screen.getByRole("button", { name: "Schedule Routine" });
		expect(save).toBeDisabled();
		await user.type(name, "Wrap Up");
		await user.click(save);
		expect(submit).toHaveBeenCalledWith("post", "/api/chat/routines", {
			body: {
				name: "Wrap Up",
				instructions: expect.stringContaining("goals"),
				cadence: "friday",
				local_time: "15:00",
				timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
			},
		});
	});
	it("keeps the owner's chat and removal available while scheduling is disabled", async () => {
		load.mockReturnValue({
			data: { can_schedule: false, limit: 5, routines: [routine] },
			refetch: vi.fn(),
		});
		const open = vi.fn();
		const { user } = renderWithProviders(
			<RoutinesLibrary onOpenChat={open} />,
		);
		expect(screen.getByRole("button", { name: "Resume" })).toBeDisabled();
		expect(
			screen.queryByRole("button", { name: "New Routine" }),
		).toBeNull();
		await user.click(screen.getByRole("button", { name: "Reflection" }));
		expect(open).toHaveBeenCalledWith("chat");
		await user.click(
			screen.getByRole("button", { name: "Remove Reflection" }),
		);
		expect(submit).not.toHaveBeenCalled();
		await user.click(screen.getByRole("button", { name: "Remove" }));
		await waitFor(() =>
			expect(submit).toHaveBeenCalledWith(
				"delete",
				"/api/chat/routines/{routine_id}",
				{ params: { path: { routine_id: "routine" } } },
			),
		);
	});
	it("schedules a specific date with an explicitly selected Chat agent", async () => {
		const { user } = renderWithProviders(
			<RoutinesLibrary onOpenChat={vi.fn()} />,
		);
		await user.click(
			screen.getByRole("button", { name: "Use This Example" }),
		);
		await user.click(screen.getByLabelText("Agent"));
		expect(
			screen.queryByRole("option", { name: "Not in Chat" }),
		).toBeNull();
		await user.click(
			screen.getByRole("option", { name: "Briefing Agent" }),
		);
		await user.click(screen.getByLabelText("Repeat"));
		await user.click(screen.getByRole("option", { name: "Once" }));
		await user.type(screen.getByLabelText("Date"), "2030-02-04");
		await user.click(
			screen.getByRole("button", { name: "Schedule Routine" }),
		);
		expect(submit).toHaveBeenCalledWith("post", "/api/chat/routines", {
			body: expect.objectContaining({
				agent_id: "pilot",
				cadence: "once",
				run_date: "2030-02-04",
				local_time: "15:00",
			}),
		});
	});
	it.each([
		["completed", "Completed"],
		["failed", "Failed"],
		[null, "Missed"],
	])(
		"shows a finished one-off as %s and releases its slot",
		(status, label) => {
			load.mockReturnValue({
				data: {
					can_schedule: true,
					limit: 1,
					routines: [
						{
							...routine,
							cadence: "once",
							run_date: "2026-01-01",
							ended_at: "2026-01-01T20:00Z",
							last_run_status: status,
						},
					],
				},
			});
			renderWithProviders(<RoutinesLibrary onOpenChat={vi.fn()} />);
			expect(screen.getByText(label as string)).toBeInTheDocument();
			expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
			expect(
				screen.getByRole("button", { name: "New Routine" }),
			).toBeEnabled();
		},
	);
	it("preserves edits after a save failure", async () => {
		load.mockReturnValue({
			data: { can_schedule: true, limit: 5, routines: [routine] },
			refetch: vi.fn(),
		});
		submit.mockRejectedValueOnce(new Error("Rejected"));
		const { user } = renderWithProviders(
			<RoutinesLibrary onOpenChat={vi.fn()} />,
		);
		await user.click(
			screen.getByRole("button", { name: "Edit Reflection" }),
		);
		await user.type(screen.getByLabelText("Instructions"), " and goals");
		await user.click(screen.getByRole("button", { name: "Save Changes" }));
		expect(await screen.findByRole("alert")).toHaveTextContent(
			"Couldn’t save",
		);
		expect(screen.getByLabelText("Instructions")).toHaveValue(
			"Ask about last week and goals",
		);
	});
});
