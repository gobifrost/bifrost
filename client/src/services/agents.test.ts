import { beforeEach, describe, expect, it, vi } from "vitest";

const { useQuery } = vi.hoisted(() => ({ useQuery: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ $api: { useQuery } }));

import { useAgentStats, useFleetStats } from "./agents";

beforeEach(() => useQuery.mockReset());

describe("agent stats", () => {
	it("requests one agent's stats once the agent is known", () => {
		useAgentStats("agent-1", 30);
		useAgentStats(undefined);

		expect(useQuery).toHaveBeenNthCalledWith(
			1,
			"get",
			"/api/agents/{agent_id}/stats",
			{
				params: {
					path: { agent_id: "agent-1" },
					query: { window_days: 30 },
				},
			},
			{ enabled: true },
		);
		expect(useQuery.mock.calls[1]![3]).toEqual({ enabled: false });
	});

	it("requests fleet stats for the last seven days by default", () => {
		useFleetStats();

		expect(useQuery).toHaveBeenCalledWith(
			"get",
			"/api/agents/stats/fleet",
			{ params: { query: { window_days: 7 } } },
		);
	});
});
