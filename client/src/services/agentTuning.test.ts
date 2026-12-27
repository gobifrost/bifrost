import { beforeEach, expect, it, vi } from "vitest";

const { useMutation } = vi.hoisted(() => ({ useMutation: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ $api: { useMutation } }));

import { useApplyTuning, useTuningDryRun, useTuningSession } from "./agentTuning";

beforeEach(() => useMutation.mockReset());

it.each([
	["proposal", useTuningSession, "/api/agents/{agent_id}/tuning-session"],
	[
		"dry run",
		useTuningDryRun,
		"/api/agents/{agent_id}/tuning-session/dry-run",
	],
	["apply", useApplyTuning, "/api/agents/{agent_id}/tuning-session/apply"],
])("posts the %s to its endpoint", (_name, hook, path) => {
	hook();

	expect(useMutation).toHaveBeenCalledWith("post", path);
});
