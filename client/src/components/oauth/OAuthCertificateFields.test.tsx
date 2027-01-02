import { beforeEach, expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import {
	OAuthProviderEditor,
	type OAuthProviderData,
} from "./OAuthProviderEditor";

const { createDraft } = vi.hoisted(() => ({ createDraft: vi.fn() }));
vi.mock("@/lib/api-client", () => ({
	apiClient: {
		GET: async () => ({ data: [] }),
		POST: createDraft,
	},
}));
vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({ canAt: () => false }),
}));
vi.mock("./CertificateExpiry", () => ({
	CertificateExpiry: ({ pem }: { pem: string }) => (
		<span>Expiry of {pem}</span>
	),
}));

function renderFields(initialValues: Partial<OAuthProviderData> = {}) {
	const onSubmit = vi.fn();
	const { user } = renderWithProviders(
		<>
			<OAuthProviderEditor
				flowType="client_credentials"
				formId="credentials"
				integrationId="inventory"
				isEditMode={Boolean(initialValues.has_private_key)}
				initialValues={{
					token_endpoint_auth_method: "private_key_jwt",
					client_id: "client",
					token_url: "https://provider.example/token",
					...initialValues,
				}}
				onSubmit={onSubmit}
			/>
			<button type="submit" form="credentials">
				Save
			</button>
		</>,
	);
	return { user, onSubmit };
}

beforeEach(() => {
	createDraft.mockReset().mockResolvedValue({
		data: { draft_id: "draft", certificate: "new certificate" },
	});
});

it("restores the saved credential and removes the draft reference when a replacement is cancelled", async () => {
	const { user, onSubmit } = renderFields({
		has_private_key: true,
		certificate: "saved certificate",
	});
	await user.click(
		screen.getByRole("button", { name: "Generate Replacement" }),
	);
	expect(await screen.findByText("Expiry of new certificate")).toBeVisible();
	await user.click(
		screen.getByRole("button", { name: "Cancel Replacement" }),
	);
	expect(screen.getByText("Expiry of saved certificate")).toBeVisible();
	await user.click(screen.getByRole("button", { name: "Save" }));
	expect(onSubmit).toHaveBeenCalledWith(
		expect.objectContaining({
			certificate: "saved certificate",
			certificate_draft_id: null,
			private_key: "",
		}),
	);
});

it("discards an invalid file when switching to generation", async () => {
	const { user, onSubmit } = renderFields();
	await user.click(
		screen.getByRole("button", { name: "Use Existing Certificate" }),
	);
	await user.upload(
		screen.getByLabelText("Private Key *"),
		new File(["invalid"], "invalid.pem"),
	);
	await screen.findByRole("alert");
	await user.click(screen.getByRole("button", { name: "Generate Instead" }));
	await user.click(
		screen.getByRole("button", { name: "Generate Certificate" }),
	);
	expect(
		await screen.findByRole("link", { name: "Download Certificate" }),
	).toHaveAttribute("download", "bifrost.pem");
	expect(screen.queryByRole("alert")).toBeNull();
	await user.click(screen.getByRole("button", { name: "Save" }));
	expect(onSubmit).toHaveBeenCalledWith(
		expect.objectContaining({
			certificate_draft_id: "draft",
			private_key: "",
			entra_object_id: null,
		}),
	);
});

it("keeps provider-specific key settings under Advanced", async () => {
	const { user } = renderFields();
	const advanced = screen.getByText("Advanced").closest("details");
	expect(advanced?.open).toBe(false);
	await user.click(screen.getByText("Advanced"));
	expect(advanced?.open).toBe(true);
	await user.click(screen.getByRole("button", { name: "Help for Key ID" }));
	expect(await screen.findByRole("tooltip")).toHaveTextContent("Optional");
	expect(screen.getByLabelText("Assertion Audience")).toBeVisible();
});
