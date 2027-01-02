import { describe, expect, it, vi } from "vitest";
import { fireEvent, renderWithProviders, screen, waitFor } from "@/test-utils";
import { PemFileInput } from "./PemFileInput";

describe("PemFileInput", () => {
	it("reads a selected PEM without displaying its contents", async () => {
		const onChange = vi.fn();
		const pem =
			"-----BEGIN PRIVATE KEY-----\nprivateContent\n-----END PRIVATE KEY-----";
		const { user } = renderWithProviders(
			<PemFileInput
				id="private_key"
				help="Private key in PEM format."
				label="Private Key"
				onChange={onChange}
				onIssue={vi.fn()}
			/>,
		);
		await user.upload(
			screen.getByLabelText("Private Key"),
			new File([pem], "credential.pem"),
		);
		await waitFor(() => expect(onChange).toHaveBeenCalledWith(pem));
		expect(screen.getByRole("status")).toHaveTextContent("credential.pem");
		expect(screen.queryByText(/privateContent/)).not.toBeInTheDocument();
	});

	it("opens the picker from the whole drop zone by click or keyboard", async () => {
		const { user } = renderWithProviders(
			<PemFileInput
				id="private_key"
				help="Private key in PEM format."
				label="Private Key"
				onChange={vi.fn()}
				onIssue={vi.fn()}
			/>,
		);
		const picker = vi.spyOn(screen.getByLabelText("Private Key"), "click");
		const zone = screen.getByRole("button", { name: "Choose Private Key" });
		await user.click(zone);
		expect(picker).toHaveBeenCalledOnce();
		zone.focus();
		await user.keyboard("{Enter}");
		expect(picker).toHaveBeenCalledTimes(2);
	});

	it("reads a dropped file using the same control", async () => {
		const onChange = vi.fn();
		const pem =
			"-----BEGIN CERTIFICATE-----\npublic\n-----END CERTIFICATE-----";
		renderWithProviders(
			<PemFileInput
				id="certificate"
				help="Certificate in PEM format."
				label="Public Certificate"
				onChange={onChange}
				onIssue={vi.fn()}
			/>,
		);
		const zone = screen.getByRole("button", {
			name: "Choose Public Certificate",
		});
		fireEvent.dragOver(zone, { dataTransfer: {} });
		expect(screen.getByRole("status")).toHaveTextContent("Drop file here");
		fireEvent.dragLeave(zone);
		expect(screen.getByRole("status")).toHaveTextContent(
			"Drop a certificate here",
		);
		fireEvent.drop(zone, {
			dataTransfer: { files: [new File([pem], "certificate.pem")] },
		});
		await waitFor(() => expect(onChange).toHaveBeenCalledWith(pem));
	});

	it("rejects oversized files without reading or returning their contents", async () => {
		const onChange = vi.fn();
		const onIssue = vi.fn();
		const { user } = renderWithProviders(
			<PemFileInput
				id="private_key"
				help="Private key in PEM format."
				label="Private Key"
				onChange={onChange}
				onIssue={onIssue}
			/>,
		);
		await user.upload(
			screen.getByLabelText("Private Key"),
			new File(["x".repeat(65537)], "large.pem"),
		);
		expect(screen.getByRole("alert")).toHaveTextContent(
			"smaller than 64 KB",
		);
		expect(onChange).not.toHaveBeenCalled();
		expect(onIssue).toHaveBeenCalledWith(expect.any(String));
	});

	it("keeps the configured credential when no replacement is chosen", () => {
		const onChange = vi.fn();
		renderWithProviders(
			<PemFileInput
				id="private_key"
				help="Private key in PEM format."
				label="Private Key"
				configured
				onChange={onChange}
				onIssue={vi.fn()}
			/>,
		);
		expect(screen.getByRole("status")).toHaveTextContent(
			"Private Key Saved",
		);
		expect(onChange).not.toHaveBeenCalled();
	});

	it("rejects non-PEM content without echoing it", async () => {
		const onChange = vi.fn();
		const { user } = renderWithProviders(
			<PemFileInput
				id="private_key"
				help="Private key in PEM format."
				label="Private Key"
				onChange={onChange}
				onIssue={vi.fn()}
			/>,
		);
		await user.upload(
			screen.getByLabelText("Private Key"),
			new File(["sensitive-invalid-input"], "invalid.pem"),
		);
		expect(await screen.findByRole("alert")).toHaveTextContent(
			"Choose an unencrypted RSA private key",
		);
		expect(
			screen.queryByText(/sensitive-invalid-input/),
		).not.toBeInTheDocument();
		expect(onChange).not.toHaveBeenCalled();
	});

	it("rejects a private key dropped into the public certificate box", async () => {
		const onChange = vi.fn();
		const onIssue = vi.fn();
		renderWithProviders(
			<PemFileInput
				id="certificate"
				label="Public Certificate"
				help="Public PEM."
				onChange={onChange}
				onIssue={onIssue}
			/>,
		);
		fireEvent.drop(
			screen.getByRole("button", { name: "Choose Public Certificate" }),
			{
				dataTransfer: {
					files: [
						new File(
							[
								"-----BEGIN PRIVATE KEY-----\nsecret\n-----END PRIVATE KEY-----",
							],
							"wrong.pem",
						),
					],
				},
			},
		);
		expect(await screen.findByRole("alert")).toHaveTextContent(
			"single public certificate",
		);
		expect(onIssue).toHaveBeenLastCalledWith(
			"Choose a single public certificate in PEM or DER format.",
		);
		expect(onChange).not.toHaveBeenCalled();
		expect(screen.queryByText(/secret/)).toBeNull();
	});

	it("rejects a binary file that is not a complete X.509 certificate", async () => {
		const onChange = vi.fn();
		const { user } = renderWithProviders(
			<PemFileInput
				id="certificate"
				label="Public Certificate"
				help="Certificate"
				onChange={onChange}
				onIssue={vi.fn()}
			/>,
		);
		await user.upload(
			screen.getByLabelText("Public Certificate"),
			new File(
				[new Uint8Array([0x30, 0x03, 0x02, 0x01, 0x00])],
				"invalid.cer",
			),
		);
		expect(await screen.findByRole("alert")).toHaveTextContent(
			"PEM or DER",
		);
		expect(onChange).not.toHaveBeenCalled();
	});

	it("removes a selected public certificate and clears the filename", async () => {
		const onRemove = vi.fn();
		const { user } = renderWithProviders(
			<PemFileInput
				id="certificate"
				help="Certificate in PEM format."
				label="Public Certificate"
				onChange={vi.fn()}
				onIssue={vi.fn()}
				onRemove={onRemove}
			/>,
		);
		await user.upload(
			screen.getByLabelText("Public Certificate"),
			new File(
				[
					"-----BEGIN CERTIFICATE-----\npublic\n-----END CERTIFICATE-----",
				],
				"public.pem",
			),
		);
		await screen.findByText("public.pem");
		await user.click(
			screen.getByRole("button", { name: "Remove Certificate" }),
		);
		expect(onRemove).toHaveBeenCalledOnce();
		expect(screen.getByRole("status")).toHaveTextContent(
			"Drop a certificate",
		);
	});
});
