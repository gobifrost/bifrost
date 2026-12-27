import { expect, it, vi } from "vitest";
import { renderWithProviders, screen, within } from "@/test-utils";

vi.mock("@monaco-editor/react", () => ({
	default: ({ path, value }: { path?: string; value?: string }) => (
		<textarea aria-label={path} value={value} readOnly />
	),
}));
vi.mock("@/contexts/ThemeContext", () => ({
	useTheme: () => ({ theme: "light" }),
}));

import { FilePolicyReferencePanel } from "./FilePolicyReferencePanel";

it("lists the shared user fields and functions beside the file-only rows", async () => {
	const { user } = renderWithProviders(<FilePolicyReferencePanel />);
	await user.click(
		screen.getByRole("button", { name: "File policy reference" }),
	);

	const section = (heading: string) =>
		within(
			screen
				.getByRole("heading", { name: heading })
				.closest("section") as HTMLElement,
		);
	expect(
		section("User fields ({user: ...})").getByText("is_provider_org"),
	).toBeVisible();
	expect(
		section("Functions").getByText("has_role(role_name)"),
	).toBeVisible();
	expect(section("File fields ({file: ...})").getByText("path")).toBeVisible();
	expect(section("Actions").getByText("write")).toBeVisible();
});
