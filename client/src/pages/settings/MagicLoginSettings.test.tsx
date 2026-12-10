import { beforeEach, expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { MagicLoginSettings } from "./MagicLoginSettings";

const { useQuery, useMutation, mutate } = vi.hoisted(() => ({
	useQuery: vi.fn(),
	useMutation: vi.fn(),
	mutate: vi.fn(),
}));

vi.mock("@/lib/api-client", () => ({
	$api: { useQuery, useMutation },
}));

beforeEach(() => {
	vi.resetAllMocks();
	useQuery.mockReturnValue({ data: { enabled: false, unavailable_reason: null } });
	useMutation.mockReturnValue({ mutate });
});

it("saves a toggle through the settings API", async () => {
	const { user } = renderWithProviders(<MagicLoginSettings />);
	const setting = screen.getByRole("switch", { name: "Enable Magic Login Links" });
	expect(setting).not.toBeChecked();
	await user.click(setting);
	expect(mutate).toHaveBeenCalledWith({ body: { enabled: true } });
});

it("explains incompatible sign-in policy and blocks enabling the switch", () => {
	const reason = "This instance requires password MFA. Magic login links are unavailable.";
	useQuery.mockReturnValue({ data: { enabled: false, unavailable_reason: reason } });
	renderWithProviders(<MagicLoginSettings />);
	const setting = screen.getByRole("switch", { name: "Enable Magic Login Links" });
	expect(setting).toBeDisabled();
	expect(setting).toHaveAccessibleDescription(reason);
});
