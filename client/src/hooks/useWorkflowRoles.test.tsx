import { renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ACCESS_TOKEN_KEY } from "@/lib/auth-token";
import {
	useAssignRolesToWorkflow,
	useRemoveRoleFromWorkflow,
} from "./useWorkflowRoles";

vi.mock("sonner", () => ({ toast: { success: vi.fn() } }));

const wrapper = ({ children }: { children: ReactNode }) => (
	<QueryClientProvider client={new QueryClient()}>
		{children}
	</QueryClientProvider>
);

describe("workflow role changes", () => {
	const fetchMock = vi.fn();

	beforeEach(() => {
		const payload = btoa(JSON.stringify({ exp: Date.now() / 1000 + 3600 }));
		localStorage.setItem(ACCESS_TOKEN_KEY, `header.${payload}.signature`);
		document.cookie = "csrf_token=csrf-proof";
		fetchMock.mockReset().mockResolvedValue(new Response(null, { status: 204 }));
		vi.stubGlobal("fetch", fetchMock);
	});

	afterEach(() => {
		vi.unstubAllGlobals();
		localStorage.clear();
		document.cookie = "csrf_token=; max-age=0";
	});

	it("adds a role with the CSRF token the server requires", async () => {
		const { result } = renderHook(() => useAssignRolesToWorkflow(), { wrapper });

		await result.current.mutateAsync("workflow-1", ["role-1"]);

		const request = new Request(...(fetchMock.mock.calls[0] as [RequestInfo, RequestInit?]));
		expect(request.method).toBe("POST");
		expect(request.headers.get("X-CSRF-Token")).toBe("csrf-proof");
		await expect(request.json()).resolves.toEqual({ role_ids: ["role-1"] });
	});

	it("removes a role with the CSRF token the server requires", async () => {
		const { result } = renderHook(() => useRemoveRoleFromWorkflow(), { wrapper });

		await result.current.mutateAsync("workflow-1", "role-1");

		const request = new Request(...(fetchMock.mock.calls[0] as [RequestInfo, RequestInit?]));
		expect(request.method).toBe("DELETE");
		expect(request.headers.get("X-CSRF-Token")).toBe("csrf-proof");
	});
});
