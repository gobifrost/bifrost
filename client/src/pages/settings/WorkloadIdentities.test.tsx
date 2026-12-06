import { describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { WorkloadIdentities } from "./WorkloadIdentities";

const { canAt, useQuery } = vi.hoisted(() => ({
	canAt: vi.fn(),
	useQuery: vi.fn(),
}));
vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({ canAt }),
}));
vi.mock("@/hooks/useOrganizations", () => ({
	useOrganizations: () => ({ data: [] }),
}));
vi.mock("@/lib/api-client", () => ({
	$api: { useQuery, useMutation: () => ({ isPending: false }) },
}));

describe("WorkloadIdentities", () => {
	it("preselects a single mounted JWT and prefills provider hints", () => {
		canAt.mockReturnValue(true);
		useQuery.mockImplementation((_, path) => ({
			isSuccess: true,
			data: path.endsWith("/discover")
				? [
						{
							file: "azure-token",
							issuer: "https://issuer.example.test",
							subject: "system:serviceaccount:bifrost:api",
							client_id_hint: "entra-client",
							token_endpoint_hint:
								"https://provider.example.test/token",
						},
					]
				: [],
		}));
		renderWithProviders(<WorkloadIdentities />, {
			initialEntries: ["/settings/workload-identities?add=1"],
		});
		expect(
			screen.getByRole("dialog", { name: "Add Workload Identity" }),
		).toBeVisible();
		expect(screen.getByLabelText("Mounted JWT")).toHaveTextContent(
			"azure-token",
		);
		expect(screen.getByLabelText("Client ID")).toHaveValue("entra-client");
		expect(screen.getByLabelText("Token Endpoint")).toHaveValue(
			"https://provider.example.test/token",
		);
	});

	it("shows the mount prerequisite when discovery has no candidates", () => {
		canAt.mockReturnValue(true);
		useQuery.mockReturnValue({ data: [], isSuccess: true });
		renderWithProviders(<WorkloadIdentities />, {
			initialEntries: ["/settings/workload-identities?add=1"],
		});
		expect(screen.getByText(/No JWTs found/)).toBeVisible();
		expect(
			screen.getByRole("button", { name: "Check Again" }),
		).toBeVisible();
	});
});
