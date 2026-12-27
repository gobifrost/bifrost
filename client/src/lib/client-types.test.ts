import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { expiresSoon, getStatusLabel, isExpired } from "./client-types";

describe("getStatusLabel", () => {
	it("names known statuses and passes unknown ones through", () => {
		expect(getStatusLabel("completed")).toBe("Connected");
		expect(getStatusLabel("waiting_callback")).toBe(
			"Waiting for Authorization",
		);
		expect(getStatusLabel("paused")).toBe("paused");
	});
});

describe("token expiry", () => {
	beforeEach(() => {
		vi.useFakeTimers();
		vi.setSystemTime("2026-01-01T12:00:00Z");
	});
	afterEach(() => vi.useRealTimers());

	it("treats a missing expiry as expired", () => {
		expect(isExpired()).toBe(true);
		expect(expiresSoon()).toBe(true);
	});

	it("expires at the stated time", () => {
		expect(isExpired("2026-01-01T12:00:00Z")).toBe(true);
		expect(isExpired("2026-01-01T12:00:01Z")).toBe(false);
	});

	it("warns 45 minutes ahead unless told otherwise", () => {
		expect(expiresSoon("2026-01-01T12:45:00Z")).toBe(true);
		expect(expiresSoon("2026-01-01T12:46:00Z")).toBe(false);
		expect(expiresSoon("2026-01-01T12:46:00Z", 60)).toBe(true);
	});
});
