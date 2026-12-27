import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mockAuthFetch = vi.fn();
vi.mock("@/lib/api-client", () => ({
	authFetch: (...args: unknown[]) => mockAuthFetch(...args),
}));

import { useCronValidation } from "./cron-schedule";

beforeEach(() => {
	vi.useFakeTimers();
	mockAuthFetch.mockReset();
});
afterEach(() => vi.useRealTimers());

const settle = () => act(() => vi.advanceTimersByTimeAsync(500));

describe("useCronValidation", () => {
	it("does not call the server for a blank or disabled schedule", async () => {
		renderHook(() => useCronValidation("  ", "UTC", true));
		renderHook(() => useCronValidation("0 9 * * *", "UTC", false));
		await settle();
		expect(mockAuthFetch).not.toHaveBeenCalled();
	});

	it("hides a result as soon as the timezone it was for changes", async () => {
		const result = { valid: true, human_readable: "Every day at 9:00 AM" };
		mockAuthFetch.mockResolvedValue({ ok: true, json: async () => result });
		const { result: hook, rerender } = renderHook(
			({ timezone }) => useCronValidation(" 0 9 * * * ", timezone, true),
			{ initialProps: { timezone: "UTC" } },
		);
		await settle();
		expect(hook.current).toEqual(result);

		rerender({ timezone: "Asia/Tokyo" });
		expect(hook.current).toBeNull();
		await settle();
		expect(hook.current).toEqual(result);
		expect(JSON.parse(mockAuthFetch.mock.calls[1]![1].body)).toEqual({
			expression: "0 9 * * *",
			timezone: "Asia/Tokyo",
		});
	});

	it("reports an unreachable validator as an invalid schedule", async () => {
		mockAuthFetch.mockResolvedValue({ ok: false });
		const { result: hook } = renderHook(() =>
			useCronValidation("0 9 * * *", "UTC", true),
		);
		await settle();
		expect(hook.current).toMatchObject({
			valid: false,
			error: "Unable to connect to the validation service",
		});
	});
});
