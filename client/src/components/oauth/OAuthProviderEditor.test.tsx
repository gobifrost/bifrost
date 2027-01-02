import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { copyToClipboard } from "@/lib/clipboard";
import { toast } from "sonner";

import { CreateOAuthConnectionDialog } from "./CreateOAuthConnectionDialog";
import { OAuthProviderEditor } from "./OAuthProviderEditor";

const { mockGetAssertionSources, mockDiscoverPersonalClient } = vi.hoisted(
	() => ({
		mockGetAssertionSources: vi.fn(),
		mockDiscoverPersonalClient: vi.fn(),
	}),
);

vi.mock("@/lib/api-client", () => ({
	apiClient: {
		GET: mockGetAssertionSources,
		POST: mockDiscoverPersonalClient,
	},
}));

vi.mock("@/lib/clipboard", () => ({
	copyToClipboard: vi.fn(),
}));

vi.mock("sonner", () => ({
	toast: {
		success: vi.fn(),
		error: vi.fn(),
	},
}));

const personalClientId =
	window.location.origin +
	"/api/integrations/integration-1/personal/oauth/client-metadata.json";
const personalRedirectUri =
	window.location.origin + "/oauth/personal/integration-1";

describe("OAuthProviderEditor", () => {
	beforeEach(() => {
		vi.mocked(copyToClipboard).mockResolvedValue(true);
		vi.mocked(toast.success).mockClear();
		vi.mocked(toast.error).mockClear();
		mockGetAssertionSources.mockResolvedValue({ data: [] });
		mockDiscoverPersonalClient.mockReset();
	});

	it("renders the redirect guidance with an accessible copy button", async () => {
		const { user } = renderWithProviders(
			<>
				<OAuthProviderEditor
					flowType="authorization_code"
					redirectUri="https://app.example.com/oauth/callback/integration-1"
					onSubmit={vi.fn()}
					formId="oauth-provider-form"
				/>
			</>,
		);

		expect(screen.getByText(/your redirect uri/i)).toBeInTheDocument();
		const copyButton = screen.getByRole("button", {
			name: "Copy redirect URI",
		});
		expect(copyButton).toBeEnabled();
		await user.click(copyButton);
		expect(vi.mocked(copyToClipboard)).toHaveBeenCalledWith(
			"https://app.example.com/oauth/callback/integration-1",
		);
		await screen.findByRole("button", { name: "Redirect URI copied" });
	});

	it("shows copy failure feedback without claiming success", async () => {
		vi.mocked(copyToClipboard).mockResolvedValue(false);

		const { user } = renderWithProviders(
			<>
				<OAuthProviderEditor
					flowType="authorization_code"
					redirectUri="https://app.example.com/oauth/callback/integration-1"
					onSubmit={vi.fn()}
					formId="oauth-provider-form"
				/>
			</>,
		);

		await user.click(
			screen.getByRole("button", { name: "Copy redirect URI" }),
		);

		expect(vi.mocked(toast.success)).not.toHaveBeenCalled();
		expect(vi.mocked(toast.error)).toHaveBeenCalledWith(
			"Could not copy redirect URI",
		);
		expect(
			await screen.findByText(
				"Could not copy the redirect URI. Copy it manually.",
			),
		).toBeInTheDocument();
	});

	it("clears copied state when the redirect URI changes", async () => {
		const { user, rerender } = renderWithProviders(
			<>
				<OAuthProviderEditor
					flowType="authorization_code"
					redirectUri="https://app.example.com/oauth/callback/integration-1"
					onSubmit={vi.fn()}
					formId="oauth-provider-form"
				/>
			</>,
		);

		await user.click(
			screen.getByRole("button", { name: "Copy redirect URI" }),
		);
		await screen.findByRole("button", { name: "Redirect URI copied" });

		rerender(
			<>
				<OAuthProviderEditor
					flowType="authorization_code"
					redirectUri="https://app.example.com/oauth/callback/integration-2"
					onSubmit={vi.fn()}
					formId="oauth-provider-form"
				/>
			</>,
		);

		expect(
			screen.getByRole("button", { name: "Copy redirect URI" }),
		).toBeInTheDocument();
		expect(
			screen.queryByText(
				"Could not copy the redirect URI. Copy it manually.",
			),
		).not.toBeInTheDocument();
	});

	it("submits a client credentials payload and clears the authorization URL", async () => {
		const onSubmit = vi.fn();
		const { user } = renderWithProviders(
			<>
				<OAuthProviderEditor
					flowType="client_credentials"
					flowTypeSwitchable={false}
					onSubmit={onSubmit}
					formId="oauth-provider-form"
				/>
				<button type="submit" form="oauth-provider-form">
					Save
				</button>
			</>,
		);

		await user.type(screen.getByLabelText(/client id/i), "client-123");
		await user.type(screen.getByLabelText(/client secret/i), "secret-123");
		await user.type(
			screen.getByLabelText(/token url/i),
			"https://token.example.com",
		);
		await user.type(
			screen.getByLabelText(/audience/i),
			"https://api.example.com",
		);
		await user.type(screen.getByLabelText(/scopes/i), "read write");
		await user.click(screen.getByRole("button", { name: "Save" }));

		expect(onSubmit).toHaveBeenCalledWith(
			expect.objectContaining({
				oauth_flow_type: "client_credentials",
				client_id: "client-123",
				client_secret: "secret-123",
				authorization_url: null,
				token_url: "https://token.example.com",
				scopes: "read write",
				audience: "https://api.example.com",
			}),
		);
	});

	it("discovers a Bifrost Client Identity for a personal-enabled integration", async () => {
		mockDiscoverPersonalClient.mockResolvedValue({
			data: {
				client_id: personalClientId,
				authorization_url: "https://issuer.example.com/authorize",
				token_url: "https://issuer.example.com/token",
				redirect_uri: personalRedirectUri,
			},
			error: undefined,
		});
		const onSubmit = vi.fn();
		const { user } = renderWithProviders(
			<>
				<OAuthProviderEditor
					flowType="authorization_code"
					personalOAuthEnabled
					integrationId="integration-1"
					onSubmit={onSubmit}
					formId="oauth-provider-form"
				/>
				<button type="submit" form="oauth-provider-form">
					Save
				</button>
			</>,
		);

		expect(
			screen.getByRole("switch", { name: "Use Bifrost Client Identity" }),
		).toBeChecked();
		await user.type(
			screen.getByLabelText("Issuer URL"),
			"https://issuer.example.com",
		);
		await user.click(
			screen.getByRole("button", {
				name: "Discover Bifrost Client Identity",
			}),
		);

		expect(mockDiscoverPersonalClient).toHaveBeenCalledWith(
			"/api/integrations/{integration_id}/personal/oauth/discover",
			{
				params: { path: { integration_id: "integration-1" } },
				body: { issuer: "https://issuer.example.com" },
			},
		);
		expect(
			await screen.findByText("Bifrost Client Identity is ready."),
		).toBeInTheDocument();
		expect(
			screen.queryByLabelText("Client Secret"),
		).not.toBeInTheDocument();
		const authorization = screen.getByLabelText(/authorization url/i);
		const token = screen.getByLabelText(/token url/i);
		expect(authorization).toHaveValue(
			"https://issuer.example.com/authorize",
		);
		expect(token).toHaveValue("https://issuer.example.com/token");
		await user.clear(authorization);
		await user.paste("https://issuer.example.com/{entity_id}/authorize");
		await user.clear(token);
		await user.paste("https://issuer.example.com/{entity_id}/token");
		expect(
			screen.getByLabelText("OAuth Resource URL (Optional)"),
		).toBeInTheDocument();
		await user.type(
			screen.getByLabelText("OAuth Resource URL (Optional)"),
			"https://api.example.com",
		);
		await user.type(
			screen.getByLabelText("Scopes (comma or space separated)"),
			"openid profile",
		);

		await user.click(screen.getByRole("button", { name: "Save" }));
		expect(onSubmit).toHaveBeenCalledWith(
			expect.objectContaining({
				client_id: personalClientId,
				client_secret: "",
				authorization_url:
					"https://issuer.example.com/{entity_id}/authorize",
				token_url: "https://issuer.example.com/{entity_id}/token",
				audience: "https://api.example.com",
				scopes: "openid profile",
			}),
		);
	});

	it("invalidates discovered client metadata when the issuer changes", async () => {
		mockDiscoverPersonalClient.mockResolvedValue({
			data: {
				client_id: personalClientId,
				authorization_url: "https://issuer.example.com/authorize",
				token_url: "https://issuer.example.com/token",
				redirect_uri: personalRedirectUri,
			},
			error: undefined,
		});
		const onSubmit = vi.fn();
		const { user } = renderWithProviders(
			<>
				<OAuthProviderEditor
					flowType="authorization_code"
					personalOAuthEnabled
					integrationId="integration-1"
					onSubmit={onSubmit}
					formId="oauth-provider-form"
				/>
				<button type="submit" form="oauth-provider-form">
					Save
				</button>
			</>,
		);

		expect(
			screen.getByRole("switch", { name: "Use Bifrost Client Identity" }),
		).toBeChecked();
		const issuer = screen.getByLabelText("Issuer URL");
		await user.type(issuer, "https://issuer.example.com");
		await user.click(
			screen.getByRole("button", {
				name: "Discover Bifrost Client Identity",
			}),
		);
		await screen.findByText("Bifrost Client Identity is ready.");

		await user.type(issuer, "/different");
		await user.click(screen.getByRole("button", { name: "Save" }));

		expect(onSubmit).not.toHaveBeenCalled();
		expect(
			await screen.findByText(
				"Discover the Bifrost Client Identity before saving this connection.",
			),
		).toBeInTheDocument();
	});

	it("clears discovered metadata when switching back to a registered client", async () => {
		mockDiscoverPersonalClient.mockResolvedValue({
			data: {
				client_id: personalClientId,
				authorization_url: "https://issuer.example.com/authorize",
				token_url: "https://issuer.example.com/token",
				redirect_uri: personalRedirectUri,
			},
			error: undefined,
		});
		const { user } = renderWithProviders(
			<OAuthProviderEditor
				flowType="authorization_code"
				personalOAuthEnabled
				integrationId="integration-1"
				onSubmit={vi.fn()}
			/>,
		);

		const toggle = screen.getByRole("switch", {
			name: "Use Bifrost Client Identity",
		});
		expect(toggle).toBeChecked();
		await user.type(
			screen.getByLabelText("Issuer URL"),
			"https://issuer.example.com",
		);
		await user.click(
			screen.getByRole("button", {
				name: "Discover Bifrost Client Identity",
			}),
		);
		await screen.findByText("Bifrost Client Identity is ready.");

		await user.click(toggle);
		expect(screen.getByLabelText("Client ID *")).toHaveValue("");
	});

	it("keeps the personal callback visible for an existing Bifrost Client Identity", () => {
		renderWithProviders(
			<OAuthProviderEditor
				flowType="authorization_code"
				personalOAuthEnabled
				integrationId="integration-1"
				isEditMode
				initialValues={{
					client_id: personalClientId,
					authorization_url:
						"https://issuer.example.com/{tenant}/authorize",
					token_url: "https://issuer.example.com/{tenant}/token",
				}}
				onSubmit={vi.fn()}
			/>,
		);

		expect(screen.getByText(personalRedirectUri)).toBeInTheDocument();
		expect(
			screen.getByText("Bifrost Client Identity is ready."),
		).toBeInTheDocument();
	});

	it("does not offer Bifrost Client Identity for an existing registered client", () => {
		renderWithProviders(
			<OAuthProviderEditor
				flowType="authorization_code"
				personalOAuthEnabled
				integrationId="integration-1"
				redirectUri="https://bifrost.example/oauth/shared"
				isEditMode
				initialValues={{
					client_id: "existing-client-id",
					authorization_url: "https://issuer.example.com/authorize",
					token_url: "https://issuer.example.com/token",
				}}
				onSubmit={vi.fn()}
			/>,
		);

		expect(screen.getByText(personalRedirectUri)).toBeInTheDocument();
		expect(
			screen.getByText("https://bifrost.example/oauth/shared"),
		).toBeInTheDocument();
		expect(
			screen.queryByRole("switch", {
				name: "Use Bifrost Client Identity",
			}),
		).not.toBeInTheDocument();
	});

	it("selects a deployment-managed identity and submits its source binding", async () => {
		const onSubmit = vi.fn();
		mockGetAssertionSources.mockResolvedValue({
			data: [
				{
					id: "entra-attendance",
					name: "Teams Attendance",
					client_id: "registered-client-id",
					token_endpoint: "https://login.example.test/token",
					scope: "https://graph.example.test/.default",
				},
			],
		});
		const { user } = renderWithProviders(
			<>
				<OAuthProviderEditor
					flowType="client_credentials"
					flowTypeSwitchable={false}
					onSubmit={onSubmit}
					formId="oauth-provider-form"
				/>
				<button type="submit" form="oauth-provider-form">
					Verify and Save
				</button>
			</>,
		);

		await screen.findByRole("combobox", { name: "Client Authentication" });
		await user.click(screen.getByLabelText("Client Authentication"));
		await user.click(screen.getByRole("option", { name: "Workload JWT" }));
		await user.click(screen.getByLabelText("Identity Source"));
		await user.click(
			screen.getByRole("option", { name: "Teams Attendance" }),
		);

		expect(screen.getByLabelText("Client ID")).toHaveValue(
			"registered-client-id",
		);
		expect(screen.getByLabelText("Token Endpoint")).toHaveValue(
			"https://login.example.test/token",
		);
		expect(screen.getByLabelText("Scope")).toHaveValue(
			"https://graph.example.test/.default",
		);
		expect(screen.getByLabelText("Client ID")).toHaveAttribute("readonly");
		expect(
			screen.getByText(
				"Bifrost verifies this deployment-managed identity before saving the connection.",
			),
		).toBeInTheDocument();

		await user.click(
			screen.getByRole("button", { name: "Verify and Save" }),
		);
		expect(onSubmit).toHaveBeenCalledWith(
			expect.objectContaining({
				assertion_source_id: "entra-attendance",
				client_id: "registered-client-id",
				client_secret: "",
				token_url: "https://login.example.test/token",
				scopes: "https://graph.example.test/.default",
			}),
		);
	});

	it("shows an unavailable saved identity source without discarding its selection", async () => {
		const { user } = renderWithProviders(
			<OAuthProviderEditor
				flowType="client_credentials"
				flowTypeSwitchable={false}
				initialValues={{
					assertion_source_id: "removed-source",
					assertion_source_name: "Retired Teams Identity",
				}}
				onSubmit={vi.fn()}
			/>,
		);

		expect(await screen.findByRole("alert")).toHaveTextContent(
			"Identity Source Unavailable",
		);
		await user.click(screen.getByLabelText("Identity Source"));
		expect(
			screen.getByRole("option", {
				name: /Identity Source Unavailable — Retired Teams Identity/,
			}),
		).toHaveAttribute("data-disabled");
	});

	it("keeps Client Secret available when the identity source lookup fails", async () => {
		mockGetAssertionSources.mockRejectedValue(
			new Error("deployment unavailable"),
		);
		renderWithProviders(
			<OAuthProviderEditor
				flowType="client_credentials"
				flowTypeSwitchable={false}
				onSubmit={vi.fn()}
			/>,
		);

		expect(
			await screen.findByText(
				"Could not load identity sources. Client Secret remains available; try again before switching authentication methods.",
			),
		).toBeInTheDocument();
		expect(screen.getByLabelText(/Client Secret/)).toBeInTheDocument();
	});

	it("offers workload identity only when explicitly enabled", async () => {
		const { user } = renderWithProviders(
			<OAuthProviderEditor
				flowType="authorization_code"
				allowWorkloadIdentity
				onSubmit={vi.fn()}
			/>,
		);

		await user.click(
			screen.getByRole("combobox", { name: /OAuth Flow Type/ }),
		);
		expect(
			screen.getByRole("option", {
				name: "SDK-Managed Workload Identity",
			}),
		).toBeInTheDocument();
		await user.click(
			screen.getByRole("option", {
				name: "SDK-Managed Workload Identity",
			}),
		);

		expect(screen.getByLabelText("Tenant ID")).toBeInTheDocument();
		expect(
			screen.queryByLabelText(/client secret/i),
		).not.toBeInTheDocument();
		expect(screen.queryByLabelText(/token url/i)).not.toBeInTheDocument();
		expect(
			screen.getByRole("button", {
				name: "Authentication is handled by your workflow’s provider SDK using a configured runtime identity. Configure identity trust and permissions externally. Bifrost does not obtain or refresh tokens in this mode.",
			}),
		).toBeInTheDocument();
	});

	it("warns before an existing connection switches to workload identity", async () => {
		const { user } = renderWithProviders(
			<OAuthProviderEditor
				flowType="authorization_code"
				allowWorkloadIdentity
				isEditMode
				onSubmit={vi.fn()}
			/>,
		);
		await user.click(
			screen.getByRole("combobox", { name: /OAuth Flow Type/ }),
		);
		await user.click(
			screen.getByRole("option", {
				name: "SDK-Managed Workload Identity",
			}),
		);
		expect(
			screen.getByText(
				"Switching to SDK-Managed Workload Identity removes this connection’s stored OAuth credentials. Workflows must use their provider SDK.",
			),
		).toBeInTheDocument();
	});
	it("ignores a clipboard operation completing after unmount", async () => {
		let finish!: (value: boolean) => void;
		vi.mocked(copyToClipboard).mockImplementationOnce(
			() =>
				new Promise<boolean>((resolve) => {
					finish = resolve;
				}),
		);
		const { user, unmount } = renderWithProviders(
			<OAuthProviderEditor
				flowType="authorization_code"
				redirectUri="https://example.test/callback"
				onSubmit={vi.fn()}
			/>,
		);
		await user.click(
			screen.getByRole("button", { name: "Copy redirect URI" }),
		);
		unmount();
		finish(true);
		await Promise.resolve();
		expect(toast.success).not.toHaveBeenCalled();
	});

	it("selects private key authentication and submits a PEM with provider options", async () => {
		const onSubmit = vi.fn();
		const { user } = renderWithProviders(
			<>
				<OAuthProviderEditor
					flowType="client_credentials"
					onSubmit={onSubmit}
					formId="jwt-form"
					initialValues={{
						client_id: "service-client",
						token_url: "https://issuer.example/token",
						client_secret: "old-secret",
					}}
				/>
				<button type="submit" form="jwt-form">
					Save
				</button>
			</>,
		);
		await user.click(
			screen.getByRole("combobox", { name: "Client Authentication" }),
		);
		await user.click(
			screen.getByRole("option", {
				name: "Private Key JWT (Certificate or Key Pair)",
			}),
		);
		expect(
			screen.queryByLabelText(/client secret/i),
		).not.toBeInTheDocument();
		const pem =
			"-----BEGIN PRIVATE KEY-----\nexample\n-----END PRIVATE KEY-----";
		await user.upload(
			screen.getByLabelText("Private Key *"),
			new File([pem], "signer.pem"),
		);
		await screen.findByText("signer.pem");
		await user.click(screen.getByText("Advanced"));
		await user.type(screen.getByLabelText("Key ID"), "registered-key");
		await user.type(
			screen.getByLabelText("Assertion Audience"),
			"https://issuer.example/",
		);
		await user.click(screen.getByRole("button", { name: "Save" }));
		expect(onSubmit).toHaveBeenCalledWith(
			expect.objectContaining({
				token_endpoint_auth_method: "private_key_jwt",
				client_secret: "",
				private_key: pem,
				key_id: "registered-key",
				assertion_audience: "https://issuer.example/",
			}),
		);
	});

	it("generates an Entra certificate without sending a private key to the browser", async () => {
		const onSubmit = vi.fn();
		mockDiscoverPersonalClient.mockResolvedValue({
			data: { draft_id: "draft", certificate: "public" },
		});
		const { user } = renderWithProviders(
			<>
				<OAuthProviderEditor
					integrationId="integration-1"
					flowType="client_credentials"
					formId="entra"
					onSubmit={onSubmit}
				/>
				<button type="submit" form="entra">
					Save
				</button>
			</>,
		);
		await user.click(
			screen.getByRole("combobox", { name: "Client Authentication" }),
		);
		await user.click(
			screen.getByRole("option", { name: "Microsoft Entra Certificate" }),
		);
		expect(screen.queryByLabelText("Key ID")).not.toBeInTheDocument();
		await user.type(
			screen.getByLabelText(/Client ID/),
			"11111111-1111-4111-8111-111111111111",
		);
		await user.type(
			screen.getByLabelText(/Directory/),
			"22222222-2222-4222-8222-222222222222",
		);
		expect(
			screen.queryByLabelText(/Application Object ID/),
		).not.toBeInTheDocument();
		await user.click(
			screen.getByRole("button", { name: "Generate Certificate" }),
		);
		expect(
			await screen.findByRole("link", { name: "Download Certificate" }),
		).toHaveAttribute("download", "bifrost.cer");
		await user.click(screen.getByRole("button", { name: "Save" }));
		expect(onSubmit).toHaveBeenCalledWith(
			expect.objectContaining({
				private_key: "",
				certificate_draft_id: "draft",
				entra_object_id: "auto",
				signing_algorithm: "PS256",
				token_url:
					"https://login.microsoftonline.com/22222222-2222-4222-8222-222222222222/oauth2/v2.0/token",
				scopes: "https://graph.microsoft.com/.default",
			}),
		);
	});

	it("requires a private key for a new JWT connection", async () => {
		const onSubmit = vi.fn();
		const { user } = renderWithProviders(
			<>
				<OAuthProviderEditor
					flowType="client_credentials"
					onSubmit={onSubmit}
					formId="jwt-form"
					initialValues={{
						token_endpoint_auth_method: "private_key_jwt",
						client_id: "service",
						token_url: "https://issuer.example/token",
					}}
				/>
				<button type="submit" form="jwt-form">
					Save
				</button>
			</>,
		);
		await user.click(screen.getByRole("button", { name: "Save" }));
		expect(screen.getByRole("alert")).toHaveTextContent(
			"Upload a private key",
		);
		expect(onSubmit).not.toHaveBeenCalled();
	});

	it("preserves an existing server-held key without loading it into the editor", async () => {
		const onSubmit = vi.fn();
		const { user } = renderWithProviders(
			<>
				<OAuthProviderEditor
					flowType="client_credentials"
					isEditMode
					onSubmit={onSubmit}
					formId="jwt-form"
					initialValues={{
						token_endpoint_auth_method: "private_key_jwt",
						has_private_key: true,
						client_id: "service",
						token_url: "https://issuer.example/token",
					}}
				/>
				<button type="submit" form="jwt-form">
					Save
				</button>
			</>,
		);
		await user.click(screen.getByRole("button", { name: "Save" }));
		expect(onSubmit).toHaveBeenCalledWith(
			expect.objectContaining({ private_key: "", has_private_key: true }),
		);
	});
});

vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({ canAt: () => false }),
}));

const update = vi.hoisted(() => vi.fn());
const existing = {
	client_id: "11111111-1111-4111-8111-111111111111",
	oauth_flow_type: "client_credentials",
	token_url: "https://example.test/token",
};
vi.mock("@/hooks/useOAuth", () => ({
	useCreateOAuthConnection: () => ({}),
	useUpdateOAuthConnection: () => ({ mutateAsync: update }),
	useOAuthConnection: () => ({ data: existing }),
}));

it("retains the certificate and asks for an object ID only after lookup fails", async () => {
	const close = vi.fn();
	update
		.mockRejectedValueOnce({ detail: { code: "entra_object_id_required" } })
		.mockResolvedValueOnce({});
	mockDiscoverPersonalClient.mockResolvedValue({
		data: { draft_id: "saved-draft", certificate: "public" },
	});
	mockGetAssertionSources.mockResolvedValue({ data: [] });
	const { user } = renderWithProviders(
		<CreateOAuthConnectionDialog
			open
			onOpenChange={close}
			editConnectionName="Inventory"
			integrationId="integration-1"
		/>,
	);
	await user.click(
		screen.getByRole("combobox", { name: "Client Authentication" }),
	);
	await user.click(
		screen.getByRole("option", { name: "Microsoft Entra Certificate" }),
	);
	await user.type(
		screen.getByLabelText(/Directory/),
		"22222222-2222-4222-8222-222222222222",
	);
	await user.click(
		screen.getByRole("button", { name: "Generate Certificate" }),
	);
	await screen.findByRole("link", { name: "Download Certificate" });
	expect(
		screen.queryByLabelText(/Application Object ID/),
	).not.toBeInTheDocument();
	const verify = screen.getByRole("button", { name: "Verify and Save" });
	await user.click(verify);
	const id = await screen.findByLabelText(/Application Object ID/);
	expect(update.mock.calls[0][0].body.entra_object_id).toBe("auto");
	expect(close).not.toHaveBeenCalled();
	const manual = "33333333-3333-4333-8333-333333333333";
	await user.type(id, manual);
	await user.click(verify);
	expect(update.mock.calls[1][0].body).toMatchObject({
		entra_object_id: manual,
		certificate_draft_id: "saved-draft",
	});
	expect(close).toHaveBeenCalledWith(false);
});
