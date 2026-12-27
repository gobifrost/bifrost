import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
	invalidateQueries: vi.fn(),
	useMutation: vi.fn(),
	useQuery: vi.fn(),
	success: vi.fn(),
	error: vi.fn(),
}));

vi.mock("@tanstack/react-query", () => ({
	useQueryClient: () => ({ invalidateQueries: mocks.invalidateQueries }),
}));
vi.mock("@/lib/api-client", () => ({
	$api: { useMutation: mocks.useMutation, useQuery: mocks.useQuery },
}));
vi.mock("sonner", () => ({
	toast: { success: mocks.success, error: mocks.error },
}));

import {
	useConfigs,
	useDeleteConfig,
	useSetConfig,
	useUpdateConfig,
} from "./useConfig";

beforeEach(() => vi.clearAllMocks());

const callbacks = () => mocks.useMutation.mock.calls[0]![2];

describe("useConfigs", () => {
	it.each([
		["every config", undefined, undefined],
		["global configs", null, { scope: "global" }],
		["one organization's configs", "org-1", { scope: "org-1" }],
	])("requests %s", (_name, scope, query) => {
		useConfigs(scope);

		expect(mocks.useQuery).toHaveBeenCalledWith("get", "/api/config", {
			params: { query },
		});
	});
});

describe.each([
	["useSetConfig", useSetConfig, "post", "/api/config"],
	["useUpdateConfig", useUpdateConfig, "put", "/api/config/{config_id}"],
])("%s", (_name, useSave, method, path) => {
	it("refreshes the list and names the saved key", () => {
		useSave();
		callbacks().onSuccess(undefined, { body: { key: "api_url" } });

		expect(mocks.useMutation).toHaveBeenCalledWith(
			method,
			path,
			expect.any(Object),
		);
		expect(mocks.invalidateQueries).toHaveBeenCalledWith({
			queryKey: ["get", "/api/config"],
		});
		expect(mocks.success).toHaveBeenCalledWith("Configuration saved", {
			description: 'Config key "api_url" has been updated',
		});
	});

	it("shows the server's reason unless the caller handles errors", () => {
		useSave();
		callbacks().onError({ detail: "Key already exists" });

		expect(mocks.error).toHaveBeenCalledWith(
			"Failed to save configuration",
			{ description: "Key already exists" },
		);

		vi.clearAllMocks();
		useSave({ showErrorToast: false });
		callbacks().onError({ detail: "Key already exists" });

		expect(mocks.error).not.toHaveBeenCalled();
	});
});

describe("useDeleteConfig", () => {
	it("refreshes the list, and reports failures as delete failures", () => {
		useDeleteConfig();
		callbacks().onSuccess();
		callbacks().onError(new Error("offline"));

		expect(mocks.invalidateQueries).toHaveBeenCalledWith({
			queryKey: ["get", "/api/config"],
		});
		expect(mocks.success).toHaveBeenCalledWith("Configuration deleted");
		expect(mocks.error).toHaveBeenCalledWith(
			"Failed to delete configuration",
			{ description: "Unknown error" },
		);
	});
});
