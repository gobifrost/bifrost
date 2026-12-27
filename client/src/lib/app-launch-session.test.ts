import { afterEach, describe, expect, it, vi } from "vitest";

import { appLaunchSessionId } from "./app-launch-session";

describe("appLaunchSessionId", () => {
	afterEach(() => {
		sessionStorage.clear();
		vi.unstubAllGlobals();
	});

	it("keeps one opaque id across duplicate reloads in the same tab", () => {
		vi.stubGlobal("crypto", { randomUUID: vi.fn(() => "launch-session") });

		expect(appLaunchSessionId("app-1")).toBe("launch-session");
		expect(appLaunchSessionId("app-1")).toBe("launch-session");
		expect(crypto.randomUUID).toHaveBeenCalledOnce();
	});
});
