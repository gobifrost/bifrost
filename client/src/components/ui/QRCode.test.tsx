import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { QRCode } from "./QRCode";

const syntheticUri =
	"otpauth://totp/Example:demo%40example.invalid?secret=JBSWY3DPEHPK3PXP&issuer=Example";
const alt = "TOTP QR Code";

it("offers an accessible, locally generated QR image at the requested size", async () => {
	render(<QRCode data={syntheticUri} size={200} alt={alt} />);
	expect(
		screen.getByRole("status", { name: "Generating QR code" }),
	).toBeVisible();

	const image = await screen.findByRole("img", { name: alt });
	const src = image.getAttribute("src") ?? "";
	expect(src).toMatch(/^data:image\/svg\+xml,%3Csvg/);
	expect(decodeURIComponent(src)).toContain('shape-rendering="crispEdges"');
	expect(image).toHaveAttribute("width", "200");
	expect(image).toHaveAttribute("height", "200");
});

it("drops the previous image when the provisioning URI changes", async () => {
	const { rerender } = render(<QRCode data={syntheticUri} alt={alt} />);
	const firstImage = await screen.findByRole("img", { name: alt });
	const firstSource = firstImage.getAttribute("src");

	rerender(
		<QRCode data={syntheticUri.replace("demo%40", "other%40")} alt={alt} />,
	);
	expect(screen.queryByRole("img", { name: alt })).toBeNull();
	const nextImage = await screen.findByRole("img", { name: alt });
	expect(nextImage.getAttribute("src")).not.toBe(firstSource);
});

it("keeps the empty-input status accessible", () => {
	render(<QRCode data="" />);
	expect(screen.getByRole("alert")).toHaveTextContent("No data provided");
});

it("shows an accessible error when the encoder cannot fit the data", async () => {
	const error = vi.spyOn(console, "error").mockImplementation(() => {});
	try {
		render(<QRCode data={`${syntheticUri}${"x".repeat(3_000)}`} />);
		expect(await screen.findByRole("alert")).toHaveTextContent(
			"Failed to generate QR code",
		);
		expect(error).toHaveBeenCalledWith(
			"QR code generation failed:",
			expect.any(Error),
		);
	} finally {
		error.mockRestore();
	}
});
