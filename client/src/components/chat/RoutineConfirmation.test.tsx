import { beforeEach, describe, it, expect, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { RoutineConfirmation } from "./RoutineConfirmation";

const { load, mutate } = vi.hoisted(() => ({ load: vi.fn(), mutate: vi.fn() }));
vi.mock("@/lib/api-client", () => ({
	$api: {
		useQuery: load,
		useMutation: (_method: string, path: string) => ({
			mutate: (args: unknown) => mutate(path, args),
		}),
	},
}));
vi.mock("@/hooks/useAgents", () => ({ useAgents: vi.fn() }));
const row = {
	id: "routine",
	name: "Friday Reflection",
	cadence: "friday",
	instructions: "Review my goals",
	local_time: "15:00",
	timezone: "America/New_York",
	next_run_at: "2030-06-07T19:00:00Z",
	conversation_id: "review",
};
describe("Routine confirmation", () => {
	beforeEach(() => {
		mutate.mockReset();
		load.mockReturnValue({ data: { routines: [row], can_schedule: true } });
	});
	it("confirms a saved schedule without prompting or submitting anything", async () => {
		const { user } = renderWithProviders(
			<RoutineConfirmation routineId="routine" />,
		);
		const card = screen.getByRole("button", {
			name: /Friday Reflection Scheduled/,
		});
		expect(card).toHaveAttribute("aria-expanded", "false");
		expect(screen.queryByRole("dialog")).toBeNull();
		expect(screen.queryByText(row.instructions)).toBeNull();
		await user.click(card);
		expect(screen.getByText(row.instructions)).toBeInTheDocument();
		expect(screen.getByRole("link", { name: "Open Chat" })).toHaveAttribute(
			"href",
			"/chat/review",
		);
		expect(mutate).not.toHaveBeenCalled();
		await user.click(screen.getByRole("button", { name: "Pause" }));
		expect(mutate).toHaveBeenCalledWith(
			"/api/chat/routines/{routine_id}/pause",
			{ params: { path: { routine_id: "routine" } } },
		);
	});
	it("uses the owner's current schedule and hides controls for a removed routine", () => {
		renderWithProviders(<RoutineConfirmation routineId="removed" />);
		expect(screen.getByText("Routine removed")).toBeInTheDocument();
		expect(screen.queryByRole("button")).toBeNull();
	});
	it("preserves paused state when scheduling is disabled", async () => {
		load.mockReturnValue({
			data: {
				routines: [{ ...row, next_run_at: null }],
				can_schedule: false,
			},
		});
		const { user } = renderWithProviders(
			<RoutineConfirmation routineId="routine" />,
		);
		await user.click(
			screen.getByRole("button", { name: /Friday Reflection Paused/ }),
		);
		expect(screen.getByRole("button", { name: "Resume" })).toBeDisabled();
	});
});
