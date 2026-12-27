import { beforeEach, describe, expect, it, vi } from "vitest";

import { fireEvent, renderWithProviders, screen, waitFor } from "@/test-utils";

const brandingApi = vi.hoisted(() => ({
	getBranding: vi.fn(),
	resetApplicationName: vi.fn(),
	resetColor: vi.fn(),
	resetLogo: vi.fn(),
	updateBranding: vi.fn(),
	uploadLogo: vi.fn(),
}));

vi.mock("@/hooks/useBranding", () => ({
	getBranding: brandingApi.getBranding,
	updateBranding: brandingApi.updateBranding,
	uploadLogo: brandingApi.uploadLogo,
	resetLogo: brandingApi.resetLogo,
	resetColor: brandingApi.resetColor,
	resetApplicationName: brandingApi.resetApplicationName,
}));

vi.mock("@/contexts/OrgScopeContext", () => ({
	useOrgScope: () => ({ refreshBranding: vi.fn() }),
}));

vi.mock("@/lib/branding", () => ({
	applyBrandingTheme: vi.fn(),
}));

vi.mock("sonner", () => ({
	toast: { success: vi.fn(), error: vi.fn() },
}));

import { toast } from "sonner";
import { createBrandPalette } from "@/lib/brand-palette";
import { Branding } from "./Branding";

function lightPreviewPrimaryAction() {
	return screen.getAllByText("Primary action")[0];
}

describe("Branding", () => {
	beforeEach(() => {
		vi.clearAllMocks();
		brandingApi.getBranding.mockResolvedValue(null);
	});

	it("keeps the standard spacing between field labels and controls", async () => {
		renderWithProviders(<Branding />);

		const name = await screen.findByLabelText("Name");
		expect(name.parentElement).toHaveClass("space-y-2");
		expect(screen.getByLabelText("Color (Hex)").parentElement).toHaveClass(
			"space-y-2",
		);

		for (const input of screen.getAllByLabelText("Singular")) {
			expect(input.parentElement).toHaveClass("space-y-2");
		}
		for (const input of screen.getAllByLabelText("Plural")) {
			expect(input.parentElement).toHaveClass("space-y-2");
		}
	});

	it("shows a read error instead of blank branding controls when the initial load fails", async () => {
		brandingApi.getBranding.mockRejectedValueOnce(
			new Error("Synthetic failure"),
		);

		renderWithProviders(<Branding />);

		const alert = await screen.findByRole("alert");
		expect(alert).toHaveTextContent("Could not load branding settings.");
		expect(
			screen.getByRole("button", { name: "Retry branding settings" }),
		).toBeEnabled();
		expect(screen.queryByLabelText("Name")).not.toBeInTheDocument();
		expect(screen.queryByLabelText("Color (Hex)")).not.toBeInTheDocument();
	});

	it("keeps the editable default branding controls when the API returns no branding", async () => {
		renderWithProviders(<Branding />);

		const defaultPalette = createBrandPalette(null);

		expect(await screen.findByLabelText("Name")).toHaveValue("");
		expect(screen.getByLabelText("Color (Hex)")).toHaveValue(
			defaultPalette.light.primary,
		);
		expect(screen.getByLabelText("Color (Hex)")).toHaveAttribute(
			"placeholder",
			defaultPalette.light.primary,
		);
		expect(lightPreviewPrimaryAction()).toHaveStyle({
			backgroundColor: defaultPalette.light.primary,
			color: defaultPalette.light.primaryForeground,
		});
		expect(
			screen
				.getByLabelText("light theme activity gradient")
				.getAttribute("style"),
		).toContain(defaultPalette.light.activityGradient);
		expect(screen.queryByRole("alert")).not.toBeInTheDocument();
	});

	it("previews a loaded custom color with a custom activity gradient", async () => {
		brandingApi.getBranding.mockResolvedValueOnce({
			primary_color: "#3366ff",
			terminology: {
				app: { singular: "App", plural: "Apps" },
				agent: { singular: "Agent", plural: "Agents" },
				form: { singular: "Form", plural: "Forms" },
			},
		});

		renderWithProviders(<Branding />);

		const customPalette = createBrandPalette("#3366ff");

		expect(await screen.findByLabelText("Color (Hex)")).toHaveValue(
			"#3366ff",
		);
		expect(lightPreviewPrimaryAction()).toHaveStyle({
			backgroundColor: customPalette.light.primary,
			color: customPalette.light.primaryForeground,
		});
		expect(
			screen
				.getByLabelText("light theme activity gradient")
				.getAttribute("style"),
		).toContain(customPalette.light.activityGradient);
	});

	it("keeps the persisted reset in the default preview state when color resets to null", async () => {
		brandingApi.getBranding.mockResolvedValueOnce({
			primary_color: "#3366ff",
			terminology: {
				app: { singular: "App", plural: "Apps" },
				agent: { singular: "Agent", plural: "Agents" },
				form: { singular: "Form", plural: "Forms" },
			},
		});
		brandingApi.resetColor.mockResolvedValueOnce({
			primary_color: null,
			terminology: {
				app: { singular: "App", plural: "Apps" },
				agent: { singular: "Agent", plural: "Agents" },
				form: { singular: "Form", plural: "Forms" },
			},
		});

		const { user } = renderWithProviders(<Branding />);

		await screen.findByDisplayValue("#3366ff");
		await user.click(
			screen.getByRole("button", { name: "Reset to default color" }),
		);

		const defaultPalette = createBrandPalette(null);
		expect(brandingApi.resetColor).toHaveBeenCalledOnce();
		expect(screen.getByLabelText("Color (Hex)")).toHaveValue(
			defaultPalette.light.primary,
		);
		expect(lightPreviewPrimaryAction()).toHaveStyle({
			backgroundColor: defaultPalette.light.primary,
			color: defaultPalette.light.primaryForeground,
		});
	});

	it("does not persist the shown default color when saving terminology from default branding", async () => {
		brandingApi.updateBranding.mockResolvedValueOnce({
			primary_color: null,
			terminology: {
				app: { singular: "Game", plural: "Games" },
				agent: { singular: "Agent", plural: "Agents" },
				form: { singular: "Form", plural: "Forms" },
			},
		});

		const { user } = renderWithProviders(<Branding />);

		await screen.findByDisplayValue(createBrandPalette(null).light.primary);
		const appSingular = document.getElementById("app-singular");
		fireEvent.change(appSingular!, { target: { value: "Game" } });
		await user.click(
			screen.getByRole("button", { name: "Update Terminology" }),
		);

		expect(brandingApi.updateBranding).toHaveBeenCalledWith({
			terminology: {
				app: { singular: "Game", plural: "Apps" },
				agent: { singular: "Agent", plural: "Agents" },
				form: { singular: "Form", plural: "Forms" },
			},
		});
	});

	it("preserves default color semantics when saving terminology after a color reset", async () => {
		brandingApi.getBranding.mockResolvedValueOnce({
			primary_color: "#3366ff",
			terminology: {
				app: { singular: "App", plural: "Apps" },
				agent: { singular: "Agent", plural: "Agents" },
				form: { singular: "Form", plural: "Forms" },
			},
		});
		brandingApi.resetColor.mockResolvedValueOnce({
			primary_color: null,
			terminology: {
				app: { singular: "App", plural: "Apps" },
				agent: { singular: "Agent", plural: "Agents" },
				form: { singular: "Form", plural: "Forms" },
			},
		});
		brandingApi.updateBranding.mockResolvedValueOnce({
			primary_color: null,
			terminology: {
				app: { singular: "Game", plural: "Apps" },
				agent: { singular: "Agent", plural: "Agents" },
				form: { singular: "Form", plural: "Forms" },
			},
		});

		const { user } = renderWithProviders(<Branding />);

		await screen.findByDisplayValue("#3366ff");
		await user.click(
			screen.getByRole("button", { name: "Reset to default color" }),
		);
		const appSingular = document.getElementById("app-singular");
		fireEvent.change(appSingular!, { target: { value: "Game" } });
		await user.click(
			screen.getByRole("button", { name: "Update Terminology" }),
		);

		expect(brandingApi.updateBranding).toHaveBeenCalledWith({
			terminology: {
				app: { singular: "Game", plural: "Apps" },
				agent: { singular: "Agent", plural: "Agents" },
				form: { singular: "Form", plural: "Forms" },
			},
		});
	});

	it("preserves loaded branding and disables saves when a refresh fails", async () => {
		brandingApi.getBranding
			.mockResolvedValueOnce({
				application_name: "Northwind",
				primary_color: "#123456",
				terminology: {
					app: { singular: "App", plural: "Apps" },
					agent: { singular: "Agent", plural: "Agents" },
					form: { singular: "Form", plural: "Forms" },
				},
			})
			.mockRejectedValueOnce(new Error("Synthetic refresh failure"));
		brandingApi.uploadLogo.mockResolvedValue(undefined);

		const { user } = renderWithProviders(<Branding />);

		const name = await screen.findByLabelText("Name");
		await user.clear(name);
		await user.type(name, "Draft Name");

		const fileInput = document.getElementById(
			"squareLogoInput",
		) as HTMLInputElement;
		await user.upload(
			fileInput,
			new File(["synthetic"], "logo.png", { type: "image/png" }),
		);

		const alert = await screen.findByRole("alert");
		expect(alert).toHaveTextContent("Could not refresh branding settings.");
		expect(screen.getByLabelText("Name")).toHaveValue("Draft Name");
		expect(screen.getByLabelText("Color (Hex)")).toHaveValue("#123456");
		expect(
			screen.getByRole("button", { name: "Update Name" }),
		).toBeDisabled();
		expect(
			screen.getByRole("button", { name: "Update Color" }),
		).toBeDisabled();
		expect(
			screen.getByRole("button", { name: "Update Terminology" }),
		).toBeDisabled();
	});

	it("locks only the name controls while a name saves, then says why it failed", async () => {
		let refuse: (reason: Error) => void = () => undefined;
		brandingApi.updateBranding.mockReturnValueOnce(
			new Promise((_, reject) => {
				refuse = reject;
			}),
		);
		const { user } = renderWithProviders(<Branding />);
		const name = await screen.findByLabelText("Name");
		const update = screen.getByRole("button", { name: "Update Name" });

		await user.type(name, "  Northwind ");
		await user.click(update);

		await waitFor(() => expect(update).toBeDisabled());
		expect(
			screen.getByRole("button", { name: "Reset to default name" }),
		).toBeDisabled();
		expect(
			screen.getByRole("button", { name: "Update Color" }),
		).toBeEnabled();
		expect(brandingApi.updateBranding).toHaveBeenCalledWith({
			application_name: "Northwind",
		});

		refuse(new Error("Name is not allowed"));
		await waitFor(() => expect(update).toBeEnabled());
		expect(toast.error).toHaveBeenCalledExactlyOnceWith("Error", {
			description: "Name is not allowed",
		});
		expect(name).toHaveValue("  Northwind ");
	});

	it("clears the custom name when it is saved blank", async () => {
		brandingApi.getBranding.mockResolvedValueOnce({
			application_name: "Northwind",
		});
		brandingApi.resetApplicationName.mockResolvedValueOnce({
			application_name: null,
		});
		const { user } = renderWithProviders(<Branding />);

		await user.clear(await screen.findByLabelText("Name"));
		await user.click(screen.getByRole("button", { name: "Update Name" }));

		await waitFor(() =>
			expect(toast.success).toHaveBeenCalledWith(
				"Application name updated",
				{ description: "Reverted to the default name" },
			),
		);
		expect(brandingApi.updateBranding).not.toHaveBeenCalled();
	});

	it("keeps an unsaved name when another setting saves", async () => {
		brandingApi.updateBranding.mockResolvedValueOnce({
			application_name: null,
			primary_color: "#3366ff",
		});
		const { user } = renderWithProviders(<Branding />);

		await user.type(await screen.findByLabelText("Name"), "Draft Name");
		fireEvent.change(screen.getByLabelText("Color (Hex)"), {
			target: { value: "#3366ff" },
		});
		await user.click(screen.getByRole("button", { name: "Update Color" }));

		await waitFor(() =>
			expect(toast.success).toHaveBeenCalledWith("Branding updated", {
				description: "Primary color has been updated successfully",
			}),
		);
		expect(screen.getByLabelText("Name")).toHaveValue("Draft Name");
	});

	it.each([
		["square", "Square"],
		["rectangle", "Rectangle"],
	])("replaces and resets the %s logo", async (type, name) => {
		brandingApi.getBranding
			.mockResolvedValueOnce(null)
			.mockResolvedValueOnce({ [`${type}_logo_url`]: "/logo.png" });
		brandingApi.uploadLogo.mockResolvedValueOnce(undefined);
		brandingApi.resetLogo.mockResolvedValueOnce({});
		const { user } = renderWithProviders(<Branding />);
		const file = new File(["synthetic"], "logo.png", { type: "image/png" });

		fireEvent.drop(
			await screen.findByRole("button", { name: `Upload ${type} logo` }),
			{ dataTransfer: { files: [file] } },
		);

		expect(
			await screen.findByRole("img", { name: `${name} logo` }),
		).toHaveAttribute("src", "/logo.png");
		expect(brandingApi.uploadLogo).toHaveBeenCalledExactlyOnceWith(
			type,
			file,
		);
		await waitFor(() =>
			expect(toast.success).toHaveBeenCalledWith("Logo uploaded", {
				description: `${name} logo has been updated successfully`,
			}),
		);

		await user.click(
			screen.getByRole("button", { name: `Reset ${type} logo` }),
		);

		await waitFor(() =>
			expect(toast.success).toHaveBeenCalledWith("Logo reset", {
				description: `${name} logo has been reset to default`,
			}),
		);
		expect(brandingApi.resetLogo).toHaveBeenCalledExactlyOnceWith(type);
		expect(
			screen.queryByRole("img", { name: `${name} logo` }),
		).not.toBeInTheDocument();
	});

	it.each([
		{
			file: new File(["text"], "notes.txt", { type: "text/plain" }),
			title: "Invalid file type",
		},
		{
			file: new File([new Uint8Array(5 * 1024 * 1024 + 1)], "big.png", {
				type: "image/png",
			}),
			title: "File too large",
		},
	])("refuses an upload: $title", async ({ file, title }) => {
		renderWithProviders(<Branding />);

		fireEvent.drop(
			await screen.findByRole("button", { name: "Upload square logo" }),
			{ dataTransfer: { files: [file] } },
		);

		expect(toast.error).toHaveBeenCalledWith(title, expect.anything());
		expect(brandingApi.uploadLogo).not.toHaveBeenCalled();
	});
});
