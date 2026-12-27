import { QueryClient } from "@tanstack/react-query";
import { renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useMagicLoginSettings } from "./magic-login-settings";

const { useQuery, useMutation, useQueryClient } = vi.hoisted(() => ({
	useQuery: vi.fn(),
	useMutation: vi.fn(),
	useQueryClient: vi.fn(),
}));

vi.mock("@tanstack/react-query", async (importOriginal) => ({
	...(await importOriginal<typeof import("@tanstack/react-query")>()),
	useQueryClient,
}));
vi.mock("@/lib/api-client", () => ({
	$api: { useQuery, useMutation },
}));

it("replaces cached policy with the saved server result", () => {
	const queryClient = new QueryClient();
	const path = "/auth/magic-link/settings";
	const saved = { enabled: true, unavailable_reason: null };
	useQueryClient.mockReturnValue(queryClient);
	renderHook(() => useMagicLoginSettings());

	expect(useQuery).toHaveBeenCalledWith("get", path);
	expect(useMutation.mock.calls[0]?.slice(0, 2)).toEqual(["put", path]);
	useMutation.mock.calls[0]?.[2].onSuccess(saved);
	expect(queryClient.getQueryData(["get", path])).toEqual(saved);
});
