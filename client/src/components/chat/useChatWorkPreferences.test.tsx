import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen, waitFor } from "@/test-utils";

const mutateAsync = vi.fn().mockResolvedValue(undefined);
const preferenceRef: {
	data: {
		revision: number;
		state: {
			marks: Record<string, { next_up: boolean; label?: string | null }>;
			order: string[];
		};
	};
} = {
	data: { revision: 4, state: { marks: {}, order: [] } },
};
vi.mock("@/lib/api-client", () => ({
	$api: {
		useQuery: () => ({ data: preferenceRef.data, isLoading: false }),
		useMutation: () => ({ mutateAsync, isPending: false }),
	},
}));

import { act, renderHook } from "@testing-library/react";
import { useSnoozedChats, useChatWorkPreferences } from "./useChatSpaces";

function PreferencesHarness() {
	const { updatePreference } = useChatWorkPreferences();
	return (
		<>
			<button
				type="button"
				onClick={() => void updatePreference("chat-1", { next_up: true })}
			>
				Pin
			</button>
			<button
				type="button"
				onClick={() => void updatePreference("chat-2", { label: "Follow up" })}
			>
				Label
			</button>
		</>
	);
}

describe("useChatWorkPreferences", () => {
	beforeEach(() => {
		mutateAsync.mockReset();
		mutateAsync.mockResolvedValue(undefined);
		preferenceRef.data = { revision: 4, state: { marks: {}, order: [] } };
	});

	it("persists a pin in the personal Next Up order", async () => {
		const { user } = renderWithProviders(<PreferencesHarness />);
		await user.click(screen.getByRole("button", { name: "Pin" }));

		await waitFor(() =>
			expect(mutateAsync).toHaveBeenCalledWith({
				body: {
					expected_revision: 4,
					state: {
						marks: { "chat-1": { next_up: true } },
						order: ["chat-1"],
					},
				},
			}),
		);
	});

	it("preserves an existing pin's position when its label changes", async () => {
		preferenceRef.data = {
			revision: 7,
			state: {
				marks: {
					"chat-1": { next_up: true },
					"chat-2": { next_up: true },
				},
				order: ["chat-1", "chat-2"],
			},
		};
		const { user } = renderWithProviders(<PreferencesHarness />);
		await user.click(screen.getByRole("button", { name: "Label" }));

		await waitFor(() =>
			expect(mutateAsync).toHaveBeenCalledWith({
				body: expect.objectContaining({
					expected_revision: 7,
					state: expect.objectContaining({
						order: ["chat-1", "chat-2"],
						marks: expect.objectContaining({
							"chat-2": {
								next_up: true,
								label: "Follow up",
							},
						}),
					}),
				}),
			}),
		);
	});
});

it("returns a snoozed chat at its local deadline without another interaction", () => {
	vi.useFakeTimers();
	try {
		vi.setSystemTime(new Date("2026-12-08T12:00:00Z"));
		const { result, unmount } = renderHook(() => useSnoozedChats({
			ticket: { next_up: true, defer_until: "2026-12-08T12:02:00Z" },
		}));
		expect(result.current.has("ticket")).toBe(true);
		act(() => vi.advanceTimersByTime(120_000));
		expect(result.current.has("ticket")).toBe(false);
		unmount();
	} finally {
		vi.useRealTimers();
	}
});
