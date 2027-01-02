import { useIsMutating } from "@tanstack/react-query";
import { SsoExclusions } from "@/components/users/SsoExclusions";
import {
	LoginPolicy,
	PreferredSignIn,
	type LoginPreferenceValue,
} from "./oauth/PreferredSignIn";
import { OAuthReadError } from "./oauth/OAuthReadError";
import { OAuthProviderCard } from "./oauth/OAuthProviderCard";
import {
	OAuthClientAuthFields,
	type OAuthClientAuthDraft,
} from "./oauth/OAuthClientAuthFields";

/**
 * OAuth SSO Configuration Settings
 *
 * Configure OAuth SSO providers (Microsoft, Google, OIDC) for single sign-on.
 * Platform admin only.
 */

import { useAuth } from "@/contexts/AuthContext";
import { useState } from "react";
import { Input } from "@/components/ui/input";
import {
	Card,
	CardHeader,
	CardTitle,
	CardDescription,
	CardContent,
} from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
	Accordion,
	AccordionContent,
	AccordionItem,
	AccordionTrigger,
} from "@/components/ui/accordion";
import { toast } from "sonner";
import { Loader2, ExternalLink } from "lucide-react";
import {
	useOAuthConfigs,
	useUpdateOAuthLoginPreference,
	useUpdateSessionLifetime,
	useUpdateMicrosoftConfig,
	useUpdateGoogleConfig,
	useUpdateOIDCConfig,
	useDeleteOAuthConfig,
	useTestOAuthConfig,
	type OAuthProvider,
	type OAuthProviderConfig,
} from "@/services/oauth-config";

const AUTH_DEFAULTS: OAuthClientAuthDraft = {
	token_endpoint_auth_method: "client_secret_post",
	private_key: "",
	private_key_kid: "",
	private_key_alg: "RS256",
	clear_private_key: false,
	scopes: "",
};
const MICROSOFT_DEFAULTS = {
	...AUTH_DEFAULTS,
	client_id: "",
	client_secret: "",
	tenant_id: "common",
};
const GOOGLE_DEFAULTS = {
	...AUTH_DEFAULTS,
	client_id: "",
	client_secret: "",
};
const OIDC_DEFAULTS = {
	...AUTH_DEFAULTS,
	discovery_url: "",
	client_id: "",
	client_secret: "",
	display_name: "SSO",
	trust_email_for_linking: false,
};

/** The saved client authentication. The server never returns the key itself. */
function savedAuth(
	config: OAuthProviderConfig | undefined,
): OAuthClientAuthDraft {
	return {
		...AUTH_DEFAULTS,
		token_endpoint_auth_method:
			config?.token_endpoint_auth_method ?? "client_secret_post",
		private_key_kid: config?.private_key_kid ?? "",
		private_key_alg: config?.private_key_alg ?? "RS256",
		scopes: (config?.scopes ?? []).join(" "),
	};
}

function scopesPayload(value: string): string[] | null {
	const parts = value.split(/[\s,]+/).filter(Boolean);
	return parts.length ? parts : null;
}

export function OAuth() {
	const { isPlatformAdmin } = useAuth();
	const updateLifetime = useUpdateSessionLifetime();
	const savingPolicy =
		useIsMutating({
			mutationKey: ["put", "/api/settings/oauth/login-preference"],
		}) > 0;
	const policyPending = savingPolicy || updateLifetime.isPending;
	// Form state for each provider
	const [microsoftForm, setMicrosoftForm] = useState(MICROSOFT_DEFAULTS);
	const [googleForm, setGoogleForm] = useState(GOOGLE_DEFAULTS);
	const [oidcForm, setOidcForm] = useState(OIDC_DEFAULTS);
	const [sessionDaysDraft, setSessionDaysDraft] = useState<string | null>(
		null,
	);
	const [sessionDaysFailed, setSessionDaysFailed] = useState(false);
	const [loginPreferenceDraft, setLoginPreferenceDraft] =
		useState<LoginPreferenceValue | null>(null);

	// Load configurations
	const {
		data: configData,
		isLoading,
		isError,
		isFetching,
		refetch,
	} = useOAuthConfigs();

	// Mutations
	const updateMicrosoft = useUpdateMicrosoftConfig();
	const updateGoogle = useUpdateGoogleConfig();
	const updateOIDC = useUpdateOIDCConfig();
	const updateLoginPreference = useUpdateOAuthLoginPreference();
	const deleteConfig = useDeleteOAuthConfig();
	const testConfig = useTestOAuthConfig();

	if (isLoading) {
		return (
			<div
				role="status"
				aria-label="Loading SSO configuration"
				className="flex items-center justify-center py-12"
			>
				<Loader2 className="h-8 w-8 animate-spin motion-reduce:animate-none text-muted-foreground" />
			</div>
		);
	}

	const readError = isError ? (
		<OAuthReadError
			cached={!!configData}
			pending={isFetching}
			onRetry={() => {
				void refetch();
			}}
		/>
	) : null;
	if (!configData) return readError;

	const providers = configData?.providers || [];

	const microsoftConfig = providers.find((p) => p.provider === "microsoft");
	const googleConfig = providers.find((p) => p.provider === "google");
	const oidcConfig = providers.find((p) => p.provider === "oidc");
	const configuredProviders = providers.filter(
		(provider) => provider.configured,
	);
	const autoRedirectToSso =
		loginPreferenceDraft?.auto_redirect_to_sso ??
		configData?.login_preference.auto_redirect_to_sso ??
		false;
	const defaultSsoProvider = loginPreferenceDraft
		? loginPreferenceDraft.default_sso_provider
		: (configData?.login_preference.default_sso_provider ?? null);
	const passwordLoginEnabled =
		loginPreferenceDraft?.password_login_enabled ??
		configData?.login_preference.password_login_enabled ??
		true;
	const passkeyLoginEnabled =
		loginPreferenceDraft?.passkey_login_enabled ??
		configData?.login_preference.passkey_login_enabled ??
		true;

	const saveLoginPreference = async () => {
		if (updateLoginPreference.isPending || policyPending) return;
		try {
			// Built as a detached object so the payload shape stays explicit.
			const body = {
				...configData.login_preference,
				auto_redirect_to_sso: autoRedirectToSso,
				default_sso_provider: defaultSsoProvider ?? null,
				password_login_enabled: passwordLoginEnabled,
				passkey_login_enabled: passkeyLoginEnabled,
			};
			await updateLoginPreference.mutateAsync({ body });
			await refetch();
			setLoginPreferenceDraft(null);
			toast.success("Login preference updated");
		} catch (error) {
			toast.error("Failed to update login preference", {
				description:
					error instanceof Error ? error.message : "Unknown error",
			});
		}
	};

	const sessionDays =
		sessionDaysDraft ??
		String(configData.login_preference.maximum_session_days ?? 30);
	const validSessionDays =
		/^[1-9]\d*$/.test(sessionDays) && Number(sessionDays) <= 3650;
	const saveSessionDays = async () => {
		if (
			!validSessionDays ||
			policyPending ||
			updateLoginPreference.isPending
		)
			return;
		try {
			const body = { maximum_session_days: Number(sessionDays) };
			await updateLifetime.mutateAsync({ body });
			await refetch();
			setSessionDaysDraft(null);
			setSessionDaysFailed(false);
			toast.success("Session lifetime updated");
		} catch {
			setSessionDaysFailed(true);
		}
	};

	const removeProvider = async (provider: OAuthProvider) => {
		await deleteConfig.mutateAsync({ params: { path: { provider } } });
		await refetch();
	};
	const testProvider = async (provider: OAuthProvider) => {
		const { success, message } = await testConfig.mutateAsync({
			params: { path: { provider } },
		});
		return { success, message };
	};

	return (
		<div className="space-y-6">
			{readError}
			{isPlatformAdmin && configData.login_preference.maximum_session_days != null && (
				<Card>
					<CardHeader>
						<CardTitle>Session Lifetime</CardTitle>
						<CardDescription>
							Changes apply at the next sign-in. Existing sessions
							keep their current deadline. Sessions active at
							upgrade have up to 30 days from the upgrade.
						</CardDescription>
					</CardHeader>
					<CardContent className="space-y-4">
						<div className="space-y-2">
							<Label htmlFor="maximum-session-days">
								Maximum Session Lifetime (Days)
							</Label>
							<Input
								id="maximum-session-days"
								type="number"
								min="1"
								max="3650"
								step="1"
								value={sessionDays}
								onChange={(event) =>
									setSessionDaysDraft(event.target.value)
								}
							/>
							{!validSessionDays && (
								<p
									role="alert"
									className="text-sm text-destructive"
								>
									Enter a whole number from 1 to 3,650.
								</p>
							)}
						</div>
						{sessionDaysFailed && (
							<p
								role="alert"
								className="text-sm text-destructive"
							>
								Could not save session lifetime. Try again.
							</p>
						)}
						<Button
							disabled={
								!validSessionDays ||
								policyPending ||
								updateLoginPreference.isPending
							}
							onClick={() => {
								void saveSessionDays();
							}}
						>
							Save Session Lifetime
						</Button>
					</CardContent>
				</Card>
			)}
			<PreferredSignIn
				configuredProviders={configuredProviders}
				autoRedirectToSso={autoRedirectToSso}
				defaultSsoProvider={defaultSsoProvider}
				passwordLoginEnabled={passwordLoginEnabled}
				passkeyLoginEnabled={passkeyLoginEnabled}
				pending={updateLoginPreference.isPending || policyPending}
				failed={updateLoginPreference.isError}
				onChange={setLoginPreferenceDraft}
				onSave={() => {
					void saveLoginPreference();
				}}
			/>
			<LoginPolicy
				passwordLoginEnabled={passwordLoginEnabled}
				passkeyLoginEnabled={passkeyLoginEnabled}
				hasProviders={configuredProviders.length > 0}
				pending={updateLoginPreference.isPending || policyPending}
				failed={updateLoginPreference.isError}
				onChange={(policy) => {
					setLoginPreferenceDraft({
						auto_redirect_to_sso: autoRedirectToSso,
						default_sso_provider: defaultSsoProvider,
						...policy,
					});
				}}
				onSave={() => {
					void saveLoginPreference();
				}}
			/>

			<SsoExclusions />

			{/* Microsoft */}
			<OAuthProviderCard
				provider="microsoft"
				onEdit={() =>
					setMicrosoftForm({
						...savedAuth(microsoftConfig),
						client_id: microsoftConfig?.client_id ?? "",
						client_secret: "",
						tenant_id: microsoftConfig?.tenant_id ?? "common",
					})
				}
				onCancel={() => setMicrosoftForm(MICROSOFT_DEFAULTS)}
				title="Microsoft Entra ID"
				description="Allow users to sign in with their Microsoft work, school, or personal accounts."
				configured={microsoftConfig?.configured || false}
				clientId={microsoftConfig?.client_id}
				clientSecretSet={microsoftConfig?.client_secret_set || false}
				extraFields={[
					{
						label: "Tenant ID",
						value: microsoftConfig?.tenant_id,
					},
				]}
				callbackUrl={`${window.location.origin}/auth/callback/microsoft`}
				onSave={async () => {
					await updateMicrosoft.mutateAsync({
						body: {
							...microsoftForm,
							client_secret: microsoftForm.client_secret || null,
							scopes: scopesPayload(microsoftForm.scopes),
						},
					});
					await refetch();
					setMicrosoftForm(MICROSOFT_DEFAULTS);
				}}
				onDelete={async () => {
					await removeProvider("microsoft");
					setMicrosoftForm(MICROSOFT_DEFAULTS);
				}}
				onTest={() => testProvider("microsoft")}
			>
				<div className="space-y-4">
					<div className="space-y-2">
						<Label htmlFor="ms-client-id">
							Application (Client) ID
						</Label>
						<Input
							id="ms-client-id"
							placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
							value={microsoftForm.client_id}
							onChange={(e) =>
								setMicrosoftForm((prev) => ({
									...prev,
									client_id: e.target.value,
								}))
							}
						/>
					</div>
					<div className="space-y-2">
						<Label htmlFor="ms-client-secret">Client Secret</Label>
						<Input
							id="ms-client-secret"
							type="password"
							placeholder={
								microsoftConfig?.client_secret_set
									? "Enter new secret to change"
									: "Enter client secret"
							}
							value={microsoftForm.client_secret}
							onChange={(e) =>
								setMicrosoftForm((prev) => ({
									...prev,
									client_secret: e.target.value,
								}))
							}
						/>
					</div>
					<div className="space-y-2">
						<Label htmlFor="ms-tenant-id">Tenant ID</Label>
						<Input
							id="ms-tenant-id"
							placeholder="common"
							value={microsoftForm.tenant_id}
							onChange={(e) =>
								setMicrosoftForm((prev) => ({
									...prev,
									tenant_id: e.target.value,
								}))
							}
						/>
						<p className="text-xs text-muted-foreground">
							Use "common" for multi-tenant (any Microsoft
							account), "organizations" for work/school only, or a
							specific tenant ID.
						</p>
					</div>

					<Accordion type="single" collapsible className="w-full">
						<AccordionItem value="instructions">
							<AccordionTrigger className="text-sm">
								Setup Instructions
							</AccordionTrigger>
							<AccordionContent className="text-sm text-muted-foreground space-y-2">
								<ol className="list-decimal ml-4 space-y-1">
									<li>
										Go to{" "}
										<a
											href="https://portal.azure.com/#blade/Microsoft_AAD_RegisteredApps/ApplicationsListBlade"
											target="_blank"
											rel="noopener noreferrer"
											className="text-primary hover:underline inline-flex items-center gap-1"
										>
											Azure Portal App Registrations
											<ExternalLink className="h-3 w-3" />
										</a>
									</li>
									<li>
										Create a new registration or select an
										existing one
									</li>
									<li>
										Under "Authentication", add a Web
										platform redirect URI with the callback
										URL above
									</li>
									<li>
										Under "Certificates & secrets", create a
										new client secret
									</li>
									<li>
										Copy the Application ID and secret value
									</li>
								</ol>
								<p className="mt-2 font-medium">
									Required API Permissions:
								</p>
								<ul className="list-disc ml-4">
									<li>User.Read (delegated)</li>
									<li>email (delegated)</li>
									<li>openid (delegated)</li>
									<li>profile (delegated)</li>
								</ul>
							</AccordionContent>
						</AccordionItem>
					</Accordion>

					<OAuthClientAuthFields
						idPrefix="ms"
						token_endpoint_auth_method={
							microsoftForm.token_endpoint_auth_method
						}
						private_key={microsoftForm.private_key}
						private_key_kid={microsoftForm.private_key_kid}
						private_key_alg={microsoftForm.private_key_alg}
						clear_private_key={microsoftForm.clear_private_key}
						scopes={microsoftForm.scopes}
						privateKeySet={
							microsoftConfig?.private_key_set || false
						}
						onChange={(patch) =>
							setMicrosoftForm((prev) => ({ ...prev, ...patch }))
						}
					/>
				</div>
			</OAuthProviderCard>

			{/* Google */}
			<OAuthProviderCard
				provider="google"
				onEdit={() =>
					setGoogleForm({
						...savedAuth(googleConfig),
						client_id: googleConfig?.client_id ?? "",
						client_secret: "",
					})
				}
				onCancel={() => setGoogleForm(GOOGLE_DEFAULTS)}
				title="Google"
				description="Allow users to sign in with their Google accounts."
				configured={googleConfig?.configured || false}
				clientId={googleConfig?.client_id}
				clientSecretSet={googleConfig?.client_secret_set || false}
				callbackUrl={`${window.location.origin}/auth/callback/google`}
				onSave={async () => {
					await updateGoogle.mutateAsync({
						body: {
							...googleForm,
							client_secret: googleForm.client_secret || null,
							scopes: scopesPayload(googleForm.scopes),
						},
					});
					await refetch();
					setGoogleForm(GOOGLE_DEFAULTS);
				}}
				onDelete={async () => {
					await removeProvider("google");
					setGoogleForm(GOOGLE_DEFAULTS);
				}}
				onTest={() => testProvider("google")}
			>
				<div className="space-y-4">
					<div className="space-y-2">
						<Label htmlFor="google-client-id">Client ID</Label>
						<Input
							id="google-client-id"
							placeholder="xxxxxxxxxxxx.apps.googleusercontent.com"
							value={googleForm.client_id}
							onChange={(e) =>
								setGoogleForm((prev) => ({
									...prev,
									client_id: e.target.value,
								}))
							}
						/>
					</div>
					<div className="space-y-2">
						<Label htmlFor="google-client-secret">
							Client Secret
						</Label>
						<Input
							id="google-client-secret"
							type="password"
							placeholder={
								googleConfig?.client_secret_set
									? "Enter new secret to change"
									: "Enter client secret"
							}
							value={googleForm.client_secret}
							onChange={(e) =>
								setGoogleForm((prev) => ({
									...prev,
									client_secret: e.target.value,
								}))
							}
						/>
					</div>

					<Accordion type="single" collapsible className="w-full">
						<AccordionItem value="instructions">
							<AccordionTrigger className="text-sm">
								Setup Instructions
							</AccordionTrigger>
							<AccordionContent className="text-sm text-muted-foreground space-y-2">
								<ol className="list-decimal ml-4 space-y-1">
									<li>
										Go to{" "}
										<a
											href="https://console.cloud.google.com/apis/credentials"
											target="_blank"
											rel="noopener noreferrer"
											className="text-primary hover:underline inline-flex items-center gap-1"
										>
											Google Cloud Console Credentials
											<ExternalLink className="h-3 w-3" />
										</a>
									</li>
									<li>
										Create an OAuth 2.0 Client ID (Web
										application type)
									</li>
									<li>
										Add the callback URL above as an
										authorized redirect URI
									</li>
									<li>
										Copy the Client ID and Client secret
									</li>
								</ol>
								<p className="mt-2 font-medium">
									OAuth Consent Screen:
								</p>
								<ul className="list-disc ml-4">
									<li>
										Set user type (Internal for G Suite,
										External for any Google account)
									</li>
									<li>Add scopes: email, profile, openid</li>
								</ul>
							</AccordionContent>
						</AccordionItem>
					</Accordion>

					<OAuthClientAuthFields
						idPrefix="google"
						token_endpoint_auth_method={
							googleForm.token_endpoint_auth_method
						}
						private_key={googleForm.private_key}
						private_key_kid={googleForm.private_key_kid}
						private_key_alg={googleForm.private_key_alg}
						clear_private_key={googleForm.clear_private_key}
						scopes={googleForm.scopes}
						privateKeySet={googleConfig?.private_key_set || false}
						onChange={(patch) =>
							setGoogleForm((prev) => ({ ...prev, ...patch }))
						}
					/>
				</div>
			</OAuthProviderCard>

			{/* OIDC */}
			<OAuthProviderCard
				provider="oidc"
				onEdit={() =>
					setOidcForm({
						...savedAuth(oidcConfig),
						client_id: oidcConfig?.client_id ?? "",
						client_secret: "",
						discovery_url: oidcConfig?.discovery_url ?? "",
						display_name: oidcConfig?.display_name ?? "SSO",

						trust_email_for_linking:
							oidcConfig?.trust_email_for_linking ?? false,
					})
				}
				onCancel={() => setOidcForm(OIDC_DEFAULTS)}
				title="OIDC Provider"
				description="Allow users to sign in with any OpenID Connect provider (Okta, Auth0, Keycloak, etc.)."
				configured={oidcConfig?.configured || false}
				clientId={oidcConfig?.client_id}
				clientSecretSet={oidcConfig?.client_secret_set || false}
				extraFields={[
					{
						label: "Discovery URL",
						value: oidcConfig?.discovery_url,
					},
					{
						label: "Button Label",
						value: oidcConfig?.display_name,
					},
				]}
				callbackUrl={`${window.location.origin}/auth/callback/oidc`}
				onSave={async () => {
					await updateOIDC.mutateAsync({
						body: {
							...oidcForm,
							client_secret: oidcForm.client_secret || null,
							scopes: scopesPayload(oidcForm.scopes),
						},
					});
					await refetch();
					setOidcForm(OIDC_DEFAULTS);
				}}
				onDelete={async () => {
					await removeProvider("oidc");
					setOidcForm(OIDC_DEFAULTS);
				}}
				onTest={() => testProvider("oidc")}
			>
				<div className="space-y-4">
					<div className="space-y-2">
						<Label htmlFor="oidc-discovery-url">
							Discovery URL
						</Label>
						<Input
							id="oidc-discovery-url"
							placeholder="https://provider.com/.well-known/openid-configuration"
							value={oidcForm.discovery_url}
							onChange={(e) =>
								setOidcForm((prev) => ({
									...prev,
									discovery_url: e.target.value,
								}))
							}
						/>
						<p className="text-xs text-muted-foreground">
							The OIDC discovery endpoint URL (must be HTTPS)
						</p>
					</div>
					<div className="space-y-2">
						<Label htmlFor="oidc-client-id">Client ID</Label>
						<Input
							id="oidc-client-id"
							placeholder="Enter client ID"
							value={oidcForm.client_id}
							onChange={(e) =>
								setOidcForm((prev) => ({
									...prev,
									client_id: e.target.value,
								}))
							}
						/>
					</div>
					<div className="space-y-2">
						<Label htmlFor="oidc-client-secret">
							Client Secret
						</Label>
						<Input
							id="oidc-client-secret"
							type="password"
							placeholder={
								oidcConfig?.client_secret_set
									? "Enter new secret to change"
									: "Enter client secret"
							}
							value={oidcForm.client_secret}
							onChange={(e) =>
								setOidcForm((prev) => ({
									...prev,
									client_secret: e.target.value,
								}))
							}
						/>
					</div>
					<div className="space-y-2">
						<Label htmlFor="oidc-display-name">Button Label</Label>
						<Input
							id="oidc-display-name"
							placeholder="SSO"
							value={oidcForm.display_name}
							onChange={(e) =>
								setOidcForm((prev) => ({
									...prev,
									display_name: e.target.value,
								}))
							}
						/>
						<p className="text-xs text-muted-foreground">
							Text shown on the login button (e.g., "Okta",
							"Auth0", "Company SSO")
						</p>
					</div>
					<div className="space-y-2">
						<div className="flex items-start justify-between gap-4">
							<Label htmlFor="oidc-trust-email">
								Trust Provider Email for Account Linking
							</Label>
							<Switch
								id="oidc-trust-email"
								aria-describedby="oidc-trust-email-description"
								checked={oidcForm.trust_email_for_linking}
								onCheckedChange={(checked) =>
									setOidcForm((prev) => ({
										...prev,
										trust_email_for_linking: checked,
									}))
								}
							/>
						</div>
						<p
							id="oidc-trust-email-description"
							className="text-sm text-muted-foreground"
						>
							Allow this provider’s email addresses to link
							accounts and assign organizations without a
							verified-email claim. Enable only if the provider
							controls email addresses and prevents users from
							choosing another person’s address.
						</p>
					</div>

					<Accordion type="single" collapsible className="w-full">
						<AccordionItem value="instructions">
							<AccordionTrigger className="text-sm">
								Setup Instructions
							</AccordionTrigger>
							<AccordionContent className="text-sm text-muted-foreground space-y-2">
								<p>
									In your OIDC provider, create a new
									application:
								</p>
								<ol className="list-decimal ml-4 space-y-1">
									<li>
										Set the application type to "Web" or
										"Regular Web Application"
									</li>
									<li>
										Add the callback URL above as a redirect
										URI
									</li>
									<li>
										Enable the scopes: openid, email,
										profile
									</li>
									<li>
										Copy the discovery URL, client ID, and
										client secret
									</li>
								</ol>
								<p className="mt-2 font-medium">
									Discovery URL Examples:
								</p>
								<ul className="list-disc ml-4 font-mono text-sm [overflow-wrap:anywhere]">
									<li>
										Okta:
										https://your-org.okta.com/.well-known/openid-configuration
									</li>
									<li>
										Auth0:
										https://your-tenant.auth0.com/.well-known/openid-configuration
									</li>
									<li>
										Keycloak:
										https://your-server/realms/your-realm/.well-known/openid-configuration
									</li>
								</ul>
							</AccordionContent>
						</AccordionItem>
					</Accordion>

					<OAuthClientAuthFields
						idPrefix="oidc"
						token_endpoint_auth_method={
							oidcForm.token_endpoint_auth_method
						}
						private_key={oidcForm.private_key}
						private_key_kid={oidcForm.private_key_kid}
						private_key_alg={oidcForm.private_key_alg}
						clear_private_key={oidcForm.clear_private_key}
						scopes={oidcForm.scopes}
						privateKeySet={oidcConfig?.private_key_set || false}
						onChange={(patch) =>
							setOidcForm((prev) => ({ ...prev, ...patch }))
						}
					/>
				</div>
			</OAuthProviderCard>
		</div>
	);
}
