/**
 * Component tests for the integration status chips and OAuth alert:
 * OAuth states (not set up, connected, expired, client credentials), their
 * actions, the defaults summary and popover, and the defaults editor.
 */

import { describe, it, expect, vi } from "vitest";
import { renderWithProviders, screen, within } from "@/test-utils";
import {
	IntegrationOAuthAlert,
	IntegrationStatusChips,
	type IntegrationOverviewProps,
} from "./IntegrationOverview";

function renderOverview(overrides: Partial<IntegrationOverviewProps> = {}) {
	const handlers = {
		onOpenDefaultsDialog: vi.fn(),
		onOAuthConnect: vi.fn(),
		onOAuthRefresh: vi.fn(),
		onEditOAuthConfig: vi.fn(),
		onDeleteOAuthConfig: vi.fn(),
		onCreateOAuthConfig: vi.fn(),
	};
	const props: IntegrationOverviewProps = {
		integration: {
			name: "Test",
			has_oauth_config: false,
			config_schema: [],
			config_defaults: {},
			default_entity_id: "common",
			entity_id_name: "Tenant ID",
		},
		oauthConfig: null,
		isOAuthConnected: false,
		isOAuthExpired: false,
		isOAuthExpiringSoon: false,
		canUseAuthCodeFlow: true,
		isAuthorizePending: false,
		isRefreshPending: false,
		canRefreshDefault: true,
		canManageDefinitions: true,
		...handlers,
		...overrides,
	};
	const utils = renderWithProviders(
		<>
			<IntegrationStatusChips {...props} />
			<IntegrationOAuthAlert {...props} />
		</>,
	);
	return { ...utils, ...handlers };
}

const connected = {
	name: "Test",
	has_oauth_config: true,
	config_schema: [],
	config_defaults: {},
	default_entity_id: null,
	entity_id_name: null,
};

describe("IntegrationStatusChips — OAuth", () => {
	it("shows configuration completeness instead of an OAuth warning for config authentication", async () => {
		const { user } = renderOverview({
			integration: {
				...connected,
				authentication_method: "config",
				config_schema: [
					{ key: "api_key", type: "secret", required: true },
				],
				config_defaults: {},
			},
		});

		expect(
			screen.getByRole("button", {
				name: "Configuration: Needs Configuration",
			}),
		).toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: /OAuth: Not Set Up/i }),
		).not.toBeInTheDocument();
		const statusButton = screen.getByRole("button", {
			name: "Configuration: Needs Configuration",
		});
		expect(statusButton.textContent).toBe("");
		await user.click(statusButton);
		expect(
			screen.getByText(
				/An organization may still be configured through its overrides/,
			),
		).toBeInTheDocument();
		expect(screen.queryByRole("alert")).not.toBeInTheDocument();
	});

	it("offers set-up from the chip when OAuth is not configured", async () => {
		const { user, onCreateOAuthConfig } = renderOverview();

		await user.click(
			screen.getByRole("button", { name: "Default OAuth: Not Set Up" }),
		);
		await user.click(screen.getByRole("button", { name: /set up oauth/i }));
		expect(onCreateOAuthConfig).toHaveBeenCalledTimes(1);
		expect(screen.queryByRole("alert")).not.toBeInTheDocument();
	});

	it("shows a connected chip whose popover reconnects, refreshes and explains the fallback", async () => {
		const { user, onOAuthConnect, onOAuthRefresh } = renderOverview({
			integration: connected,
			oauthConfig: {
				status: "completed",
				expires_at: "2030-01-01T00:00:00Z",
				oauth_flow_type: "authorization_code",
				has_refresh_token: true,
			},
			isOAuthConnected: true,
		});

		await user.click(
			screen.getByRole("button", { name: "Default OAuth: Connected" }),
		);
		expect(screen.getByText("Authorization Code")).toBeInTheDocument();
		expect(
			screen.getByText(
				/fallback for organizations without their own connection/i,
			),
		).toBeInTheDocument();
		await user.click(
			screen.getByRole("button", { name: /reconnect default/i }),
		);
		expect(onOAuthConnect).toHaveBeenCalledTimes(1);
		await user.click(
			screen.getByRole("button", { name: /refresh default token/i }),
		);
		expect(onOAuthRefresh).toHaveBeenCalledTimes(1);
	});

	it("does not offer shared service actions for Bifrost Client Identity", async () => {
		const { user } = renderOverview({
			integration: { ...connected, authentication_method: "oauth" },
			oauthConfig: {
				status: "pending",
				client_id:
					"https://app.example.com/api/integrations/integration-1/personal/oauth/client-metadata.json",
				oauth_flow_type: "authorization_code",
			},
			isBifrostClientIdentity: true,
		});

		await user.click(
			screen.getByRole("button", { name: "OAuth: Personal Only" }),
		);
		expect(
			screen.getByText(/each person signs in under user settings/i),
		).toBeVisible();
		expect(
			screen.queryByRole("button", { name: /connect default/i }),
		).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: /refresh default token/i }),
		).not.toBeInTheDocument();
	});

	it("raises an alert with the fix when the default token expired", async () => {
		const { user, onOAuthConnect } = renderOverview({
			integration: connected,
			oauthConfig: {
				status: "completed",
				oauth_flow_type: "authorization_code",
			},
			isOAuthConnected: true,
			isOAuthExpired: true,
		});

		expect(
			screen.getByRole("button", { name: "Default OAuth: Expired" }),
		).toBeInTheDocument();
		const alert = screen.getByRole("alert");
		expect(alert).toHaveTextContent(/default oauth expired/i);
		await user.click(
			within(alert).getByRole("button", { name: /reconnect default/i }),
		);
		expect(onOAuthConnect).toHaveBeenCalledTimes(1);
	});

	it("offers Get Token for client credentials that are not connected", async () => {
		const { user, onOAuthRefresh } = renderOverview({
			integration: connected,
			oauthConfig: {
				status: "pending",
				oauth_flow_type: "client_credentials",
			},
			canUseAuthCodeFlow: false,
		});

		await user.click(
			screen.getByRole("button", { name: /default oauth/i }),
		);
		await user.click(screen.getByRole("button", { name: /get token/i }));
		expect(onOAuthRefresh).toHaveBeenCalledTimes(1);
	});

	it("shows a valid short-lived app token as connected and keeps its expiry visible", async () => {
		const { user } = renderOverview({
			integration: connected,
			isOAuthConnected: true,
			isOAuthExpiringSoon: true,
			canRefreshDefault: false,
			canUseAuthCodeFlow: false,
			oauthConfig: {
				status: "completed",
				oauth_flow_type: "client_credentials",
				expires_at: new Date(Date.now() + 5 * 60_000).toISOString(),
			},
		});
		const chip = screen.getByRole("button", {
			name: "Default OAuth: Connected",
		});
		expect(chip).toHaveTextContent(/expires in/);
		await user.click(chip);
		expect(screen.getByText("Token Expires")).toBeVisible();
		expect(screen.queryByText(/consider refreshing/)).toBeNull();
		expect(
			screen.queryByRole("button", { name: "Refresh default token" }),
		).toBeNull();
		expect(screen.getByRole("button", { name: "Edit" })).toBeVisible();
	});

	it("explains why a manual token request is unavailable", async () => {
		const { user } = renderOverview({
			integration: connected,
			isOAuthConnected: false,
			canRefreshDefault: false,
			canUseAuthCodeFlow: false,
			oauthConfig: {
				status: "pending",
				oauth_flow_type: "client_credentials",
			},
		});
		await user.click(
			screen.getByRole("button", { name: /Default OAuth:/ }),
		);
		expect(
			screen.getByText(/require the Secrets Reader role/),
		).toBeVisible();
		expect(screen.queryByRole("button", { name: "Get Token" })).toBeNull();
	});

	it("distinguishes an expired short-lived token from a broken certificate", async () => {
		const { user } = renderOverview({
			integration: connected,
			isOAuthConnected: true,
			isOAuthExpired: true,
			canUseAuthCodeFlow: false,
			oauthConfig: {
				status: "completed",
				oauth_flow_type: "client_credentials",
				uses_private_key_jwt: true,
				expires_at: new Date(Date.now() - 60000).toISOString(),
			},
		});
		await user.click(
			screen.getByRole("button", { name: "Default OAuth: Expired" }),
		);
		expect(screen.getByText(/requests a fresh access token/)).toBeVisible();
		expect(screen.queryByText(/reconnect required/)).toBeNull();
		expect(screen.queryByRole("alert")).toBeNull();
	});

	it("distinguishes automatic certificate renewal from token expiration", async () => {
		const onOpenOAuthStatus = vi.fn();
		const { user } = renderOverview({
			onOpenOAuthStatus,
			integration: connected,
			isOAuthConnected: true,
			canUseAuthCodeFlow: false,
			oauthConfig: {
				status: "completed",
				oauth_flow_type: "client_credentials",
				expires_at: "2030-01-01T00:00:00Z",
				uses_private_key_jwt: true,
				certificate_renewal: { status: "verifying" },
				certificate_expires_at: new Date(
					Date.now() + 86400000,
				).toISOString(),
			},
		});
		await user.click(
			screen.getByRole("button", { name: "Default OAuth: Connected" }),
		);
		expect(onOpenOAuthStatus).toHaveBeenCalledOnce();
		expect(screen.getByText("Token Expires")).toBeVisible();
		expect(screen.getByText("Microsoft Entra Certificate")).toBeVisible();
		expect(
			screen.getByText("Verifying Replacement Certificate"),
		).toBeVisible();
		expect(screen.getByText(/Certificate expires/)).toBeVisible();
		expect(screen.queryByText(/replace it/i)).toBeNull();
	});

	it("shows when automatic renewal last succeeded and when it is due again", async () => {
		const { user } = renderOverview({
			integration: connected,
			isOAuthConnected: true,
			canUseAuthCodeFlow: false,
			oauthConfig: {
				status: "completed",
				oauth_flow_type: "client_credentials",
				uses_private_key_jwt: true,
				certificate_renewal: {
					status: "scheduled",
					last_renewed_at: "2030-01-01T12:00:00Z",
					renew_at: "2030-12-02T12:00:00Z",
				},
				certificate_expires_at: "2031-01-01T12:00:00Z",
			},
		});
		await user.click(
			screen.getByRole("button", { name: "Default OAuth: Connected" }),
		);
		expect(screen.getByText(/Automatic Renewal .*2030/)).toBeVisible();
		expect(screen.getByText(/Last renewed .*2030/)).toBeVisible();
		expect(screen.getByText(/Certificate expires .*2031/)).toBeVisible();
	});

	it("warns about manual certificate expiry before the connection menu opens", () => {
		renderOverview({
			integration: connected,
			isOAuthConnected: true,
			canUseAuthCodeFlow: false,
			oauthConfig: {
				status: "completed",
				oauth_flow_type: "client_credentials",
				uses_private_key_jwt: true,
				certificate_expires_at: new Date(
					Date.now() + 86400000,
				).toISOString(),
			},
		});
		expect(
			screen.getByRole("button", {
				name: /Connected, Certificate Expires Soon/,
			}),
		).toBeVisible();
	});

	it("shows a failed renewal and an edit action even when the token is valid", async () => {
		const { user, onEditOAuthConfig } = renderOverview({
			integration: connected,
			isOAuthConnected: true,
			canUseAuthCodeFlow: false,
			oauthConfig: {
				status: "completed",
				oauth_flow_type: "client_credentials",
				uses_private_key_jwt: true,
				certificate_renewal: {
					status: "failed",
					error: "Could not register a replacement.",
				},
			},
		});
		expect(
			screen.getByRole("button", { name: /Connected, Renewal Failed/ }),
		).toBeVisible();
		const alert = screen.getByRole("alert");
		expect(alert).toHaveTextContent("Could not register a replacement");
		await user.click(
			within(alert).getByRole("button", { name: "Edit Connection" }),
		);
		expect(onEditOAuthConfig).toHaveBeenCalledOnce();
	});
});

describe("IntegrationStatusChips — defaults", () => {
	it("summarizes defaults and lists them with secrets masked", async () => {
		const { user } = renderOverview({
			canManageDefinitions: false,
			integration: {
				name: "Test",
				has_oauth_config: false,
				config_schema: [
					{ key: "region", type: "string" },
					{ key: "api_key", type: "secret" },
					{ key: "page_size", type: "int" },
				],
				config_defaults: { region: "us", api_key: "hunter2" },
				default_entity_id: "common",
				entity_id_name: "Tenant ID",
			},
		});

		const chip = screen.getByRole("button", { name: "Defaults" });
		expect(chip).toHaveTextContent("Tenant ID: common · 2 of 3 defaults");
		await user.click(chip);
		expect(screen.getByText("us")).toBeInTheDocument();
		expect(screen.queryByText("hunter2")).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: /configure default values/i }),
		).not.toBeInTheDocument();
	});

	it("opens the defaults editor for managers", async () => {
		const { user, onOpenDefaultsDialog } = renderOverview();

		await user.click(screen.getByRole("button", { name: "Defaults" }));
		await user.click(
			screen.getByRole("button", { name: /configure default values/i }),
		);
		expect(onOpenDefaultsDialog).toHaveBeenCalledTimes(1);
	});
});
