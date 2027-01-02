import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { CertificateExpiry } from "./CertificateExpiry";

it("warns in the last 30 days and distinguishes expired certificates", () => {
	const now = Date.now();
	const days = (count: number) =>
		new Date(now + count * 86400000).toISOString();
	const { rerender } = render(<CertificateExpiry expiresAt={days(31)} />);
	expect(screen.queryByRole("alert")).toBeNull();
	rerender(<CertificateExpiry expiresAt={days(30)} />);
	expect(screen.getByRole("alert")).toHaveTextContent(
		"30 days left to replace it",
	);
	rerender(<CertificateExpiry expiresAt={days(-1)} />);
	expect(screen.getByRole("alert")).toHaveTextContent("Certificate expired");
});

it("reports a malformed upload", () => {
	render(<CertificateExpiry pem="invalid" />);
	expect(screen.getByRole("alert")).toHaveTextContent("Could not read");
});

it("shows the date without requesting manual replacement during automatic renewal", () => {
	const expiresAt = new Date(Date.now() + 86400000).toISOString();
	render(<CertificateExpiry expiresAt={expiresAt} automatic />);
	expect(screen.getByRole("alert")).toHaveTextContent("Certificate expires");
	expect(screen.getByRole("alert")).not.toHaveTextContent(/replace it/i);
});
