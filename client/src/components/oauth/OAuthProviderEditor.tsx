/**
 * OAuthProviderEditor — shared OAuth provider configuration form.
 *
 * Extracted from the inline editor in `CreateOAuthConnectionDialog` so the
 * MCP connection edit page (and any other OAuth-using flow) can render the
 * same fields with identical validation and identical "leave secret blank
 * to keep existing" semantics.
 *
 * Owns its own state. Parent renders `<OAuthProviderEditor />` and submits
 * via the `onSubmit` callback (passed plain values; the parent decides
 * whether to wrap in a dialog footer or a page-level Save button).
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Copy, Check, Info } from "lucide-react";

import { WorkloadIdentitySettingsLink } from "@/components/oauth/WorkloadIdentitySettingsLink";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import {
	Tooltip,
	TooltipContent,
	TooltipProvider,
	TooltipTrigger,
} from "@/components/ui/tooltip";
import { useWorkloadIdentityChanges } from "@/hooks/useWorkloadIdentityChanges";
import { copyToClipboard } from "@/lib/clipboard";
import { TokenEndpointAuth, type TokenMethod } from "./TokenEndpointAuth";
import { apiClient } from "@/lib/api-client";
import { OAuthFieldLabel } from "./OAuthFieldLabel";
import { toast } from "sonner";
import type { components } from "@/lib/v1";
import { OAuthCertificateFields } from "./OAuthCertificateFields";

type ConnectionRequest = components["schemas"]["CreateOAuthConnectionRequest"];

export type OAuthFlowType =
	"authorization_code" | "client_credentials" | "workload_identity";

export interface OAuthProviderData {
	token_endpoint_auth_method?: TokenMethod | "private_key_jwt";
	oauth_flow_type: OAuthFlowType;
	client_id: string;
	client_secret: string;
	private_key: string;
	entra_object_id?: string | null;
	certificate_draft_id?: string | null;
	certificate: string;
	signing_algorithm: NonNullable<ConnectionRequest["signing_algorithm"]>;
	key_id: string;
	assertion_audience: string;
	has_private_key?: boolean;
	authorization_url: string | null;
	token_url: string;
	scopes: string;
	audience: string | null;
	tenant_id: string | null;
	/** Deployment-managed client assertion source, if selected. */
	assertion_source_id: string | null;
	/** Display-only name retained when a saved source is no longer available. */
	assertion_source_name?: string | null;
}

type OAuthAssertionSource = components["schemas"]["OAuthAssertionSourcePublic"];

export interface OAuthProviderEditorProps {
	flowType: OAuthFlowType;
	initialValues?: Partial<OAuthProviderData>;
	onSubmit: (data: OAuthProviderData) => void;
	/** Read-only redirect URI shown for authorization_code flows */
	redirectUri?: string;
	/** Edit mode — secret is left blank to preserve existing */
	isEditMode?: boolean;
	/** Allow the editor to switch between flow types (defaults to true) */
	flowTypeSwitchable?: boolean;
	/** Render the form fields only — caller controls submission via a form id */
	formId?: string;
	/** Disable all inputs (e.g. while parent mutation pending) */
	disabled?: boolean;
	/** Integration-only: host runtime supplies the provider identity. */
	allowWorkloadIdentity?: boolean;
	/** Allow the public Bifrost client identity for personal OAuth connections. */
	personalOAuthEnabled?: boolean;
	/** Required to discover the Bifrost client identity for this integration. */
	integrationId?: string;
	manualRegistration?: string | undefined;
	onGeneratingChange?: (generating: boolean) => void;
	/** Lets a parent name the verification action while assertion auth is selected. */
	onAssertionAuthenticationChange?: (selected: boolean) => void;
}

const EMPTY_CLIENT_SETTINGS = {
	client_id: "",
	client_secret: "",
	authorization_url: "",
	token_url: "",
};

const DEFAULT_VALUES: OAuthProviderData = {
	oauth_flow_type: "authorization_code",
	client_id: "",
	client_secret: "",
	token_endpoint_auth_method: "client_secret_post",
	private_key: "",
	certificate: "",
	signing_algorithm: "RS256",
	key_id: "",
	assertion_audience: "",
	authorization_url: "",
	token_url: "",
	scopes: "",
	audience: "",
	tenant_id: "",
	assertion_source_id: null,
};

async function getAssertionSources(): Promise<OAuthAssertionSource[]> {
	const { data, error } = await apiClient.GET("/api/oauth/assertion-sources");
	if (error) throw error;
	return data ?? [];
}

/**
 * Standalone OAuth provider editor used by both the integrations dialog
 * (existing) and the MCP connection edit page (new).
 */
export function OAuthProviderEditor({
	flowType,
	initialValues,
	onSubmit,
	redirectUri,
	isEditMode = false,
	flowTypeSwitchable = true,
	formId,
	disabled = false,
	allowWorkloadIdentity = false,
	personalOAuthEnabled = false,
	integrationId,
	manualRegistration,
	onGeneratingChange,
	onAssertionAuthenticationChange,
}: OAuthProviderEditorProps) {
	const computedInitial = useMemo<OAuthProviderData>(
		() => ({
			...DEFAULT_VALUES,
			...initialValues,
			oauth_flow_type: initialValues?.oauth_flow_type ?? flowType,
		}),
		[initialValues, flowType],
	);

	const [data, setData] = useState<OAuthProviderData>(computedInitial);
	const bifrostClientId = integrationId
		? `${window.location.origin}/api/integrations/${integrationId}/personal/oauth/client-metadata.json`
		: null;
	const personalRedirectUri = integrationId
		? `${window.location.origin}/oauth/personal/${integrationId}`
		: null;
	const initialUsesBifrostClientIdentity =
		personalOAuthEnabled &&
		bifrostClientId !== null &&
		computedInitial.oauth_flow_type === "authorization_code" &&
		(computedInitial.client_id === bifrostClientId ||
			(!computedInitial.client_id && !isEditMode));
	const [usesBifrostClientIdentity, setUsesBifrostClientIdentity] = useState(
		initialUsesBifrostClientIdentity,
	);
	const [bifrostIssuer, setBifrostIssuer] = useState("");
	const [bifrostRedirectUri, setBifrostRedirectUri] = useState<string | null>(
		null,
	);
	const [bifrostDiscoveryError, setBifrostDiscoveryError] = useState<
		string | null
	>(null);
	const [isDiscoveringBifrostIdentity, setIsDiscoveringBifrostIdentity] =
		useState(false);
	const [generating, setGenerating] = useState(false);
	const initialAuthentication = computedInitial.entra_object_id
		? "entra"
		: computedInitial.assertion_source_id
			? "workload_jwt"
			: computedInitial.token_endpoint_auth_method === "private_key_jwt"
				? "private_key_jwt"
				: "client_secret";
	const canKeepSecret =
		isEditMode &&
		initialAuthentication === "client_secret" &&
		computedInitial.oauth_flow_type !== "workload_identity" &&
		computedInitial.token_endpoint_auth_method !== "none";
	const [clientAuthentication, setClientAuthentication] = useState<
		"client_secret" | "workload_jwt" | "private_key_jwt" | "entra"
	>(initialAuthentication);
	const [identitySourceError, setIdentitySourceError] = useState<
		string | null
	>(null);
	const [copiedRedirect, setCopiedRedirect] = useState<string | null>(null);
	const [fileIssues, setFileIssues] = useState<Record<string, string | null>>(
		{},
	);
	const [submitError, setSubmitError] = useState<string | null>(null);
	const [copyError, setCopyError] = useState<string | null>(null);
	const copyResetTimerRef = useRef<ReturnType<typeof setTimeout> | null>(
		null,
	);

	const [previousInitial, setPreviousInitial] = useState(computedInitial);
	if (previousInitial !== computedInitial) {
		setPreviousInitial(computedInitial);
		setData(computedInitial);
		setClientAuthentication(initialAuthentication);
		setUsesBifrostClientIdentity(initialUsesBifrostClientIdentity);
		setBifrostIssuer("");
		setBifrostRedirectUri(null);
		setBifrostDiscoveryError(null);
		setIdentitySourceError(null);
		setFileIssues({});
		setSubmitError(null);
	}
	const [previousUri, setPreviousUri] = useState(redirectUri);
	if (previousUri !== redirectUri) {
		setPreviousUri(redirectUri);
		setCopiedRedirect(null);
		setCopyError(null);
	}
	const copyGeneration = useRef(0);
	useEffect(
		() => () => {
			copyGeneration.current += 1;
			if (copyResetTimerRef.current)
				clearTimeout(copyResetTimerRef.current);
		},
		[redirectUri],
	);

	const assertionSourcesQuery = useQuery({
		queryKey: ["oauth-assertion-sources"],
		queryFn: getAssertionSources,
		enabled: data.oauth_flow_type === "client_credentials",
	});
	const { refetch: refreshAssertionSources } = assertionSourcesQuery;
	const handleIdentityRegistration = useCallback(() => {
		void refreshAssertionSources();
	}, [refreshAssertionSources]);
	useWorkloadIdentityChanges(
		handleIdentityRegistration,
		data.oauth_flow_type === "client_credentials",
	);
	const assertionSources = assertionSourcesQuery.data ?? [];
	const selectedAssertionSource = assertionSources.find(
		(source) => source.id === data.assertion_source_id,
	);
	const isAssertionAuthentication =
		data.oauth_flow_type === "client_credentials" &&
		clientAuthentication === "workload_jwt";
	const quickAddWorkloadIdentity = (
		<WorkloadIdentitySettingsLink
			allowedUse={{ kind: "integration" }}
			tokenEndpoint={data.token_url}
			scope={
				isAssertionAuthentication
					? data.scopes
					: data.scopes
							.split(/[\s,]+/)
							.filter(Boolean)
							.join(" ")
			}
		/>
	);
	const hasSavedAssertionSource = Boolean(data.assertion_source_id);
	const canSelectAssertionAuthentication =
		assertionSources.length > 0 || hasSavedAssertionSource;
	const sourceUnavailable =
		hasSavedAssertionSource &&
		!selectedAssertionSource &&
		!assertionSourcesQuery.isLoading &&
		!assertionSourcesQuery.isError;

	useEffect(() => {
		onAssertionAuthenticationChange?.(
			data.oauth_flow_type === "client_credentials" &&
				(clientAuthentication === "entra" ||
					(clientAuthentication === "private_key_jwt" &&
						Boolean(
							data.private_key || data.certificate_draft_id,
						) &&
						!data.token_url.includes("{")) ||
					(clientAuthentication === "workload_jwt" &&
						Boolean(data.assertion_source_id))),
		);
	}, [
		clientAuthentication,
		data.assertion_source_id,
		data.private_key,
		data.certificate_draft_id,
		data.token_url,
		data.oauth_flow_type,
		onAssertionAuthenticationChange,
	]);

	const handleCopyRedirectUri = async (uri: string) => {
		const generation = ++copyGeneration.current;
		if (copyResetTimerRef.current) clearTimeout(copyResetTimerRef.current);
		setCopiedRedirect(null);
		setCopyError(null);
		const copied = await copyToClipboard(uri);
		if (generation !== copyGeneration.current) return;
		if (!copied) {
			setCopiedRedirect(null);
			setCopyError("Could not copy the redirect URI. Copy it manually.");
			toast.error("Could not copy redirect URI");
			return;
		}

		setCopiedRedirect(uri);
		toast.success("Redirect URI copied to clipboard");
		if (copyResetTimerRef.current) {
			clearTimeout(copyResetTimerRef.current);
		}
		copyResetTimerRef.current = setTimeout(() => {
			setCopiedRedirect(null);
			copyResetTimerRef.current = null;
		}, 2000);
	};

	const hasBifrostClientId =
		bifrostClientId !== null && data.client_id === bifrostClientId;
	const showEndpoints = !usesBifrostClientIdentity || hasBifrostClientId;

	const clearDiscoveredClient = () => {
		if (!hasBifrostClientId) return;
		setData((current) => ({ ...current, ...EMPTY_CLIENT_SETTINGS }));
		setBifrostRedirectUri(null);
	};

	const handleSubmit = (e: React.FormEvent) => {
		e.preventDefault();
		if (
			usesBifrostClientIdentity &&
			(!hasBifrostClientId || !data.authorization_url || !data.token_url)
		) {
			setBifrostDiscoveryError(
				"Discover the Bifrost Client Identity before saving this connection.",
			);
			return;
		}
		if (isAssertionAuthentication && !data.assertion_source_id) {
			setIdentitySourceError(
				"Select an identity source before verifying this connection.",
			);
			return;
		}
		if (disabled || generating) return;
		if (isEntra) {
			const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
			if (
				![
					data.client_id,
					data.token_url.split("/")[3],
					...(needsObjectId ? [data.entra_object_id] : []),
				].every((id) => id && uuid.test(id))
			) {
				setSubmitError(
					"Copy the IDs from the app registration’s Overview page.",
				);
				return;
			}
		}
		if (isPrivateKeyJwt) {
			const issue = Object.values(fileIssues).find(Boolean);
			if (
				issue ||
				(!data.certificate_draft_id &&
					!data.private_key &&
					!data.has_private_key) ||
				(isEntra && !data.certificate)
			) {
				setSubmitError(
					issue ||
						(isEntra
							? "Generate a certificate or upload an existing key and certificate."
							: integrationId
								? "Generate a certificate or upload a private key before saving."
								: "Upload a private key before saving this connection."),
				);
				return;
			}
		}
		setSubmitError(null);
		onSubmit({
			...data,
			entra_object_id: isEntra
				? needsObjectId
					? data.entra_object_id
					: savedObjectId || "auto"
				: null,
			token_endpoint_auth_method: isPrivateKeyJwt
				? "private_key_jwt"
				: data.oauth_flow_type === "client_credentials" &&
					  !isAssertionAuthentication
					? "client_secret_post"
					: data.oauth_flow_type === "authorization_code" &&
						  !usesBifrostClientIdentity
						? (data.token_endpoint_auth_method ??
							"client_secret_post")
						: undefined,
			authorization_url:
				data.oauth_flow_type === "authorization_code"
					? data.authorization_url
					: null,
			client_secret:
				data.oauth_flow_type === "workload_identity" ||
				isAssertionAuthentication
					? ""
					: data.client_secret,
			token_url:
				data.oauth_flow_type === "workload_identity"
					? ""
					: data.token_url,
		});
	};

	const handleDiscoverBifrostClientIdentity = async () => {
		let issuer: URL;
		try {
			issuer = new URL(bifrostIssuer);
		} catch {
			setBifrostDiscoveryError("Enter a valid HTTPS issuer URL.");
			return;
		}
		if (issuer.protocol !== "https:") {
			setBifrostDiscoveryError("Enter a valid HTTPS issuer URL.");
			return;
		}

		setBifrostDiscoveryError(null);
		setIsDiscoveringBifrostIdentity(true);
		try {
			const { data: discovered, error } = await apiClient.POST(
				"/api/integrations/{integration_id}/personal/oauth/discover",
				{
					params: { path: { integration_id: integrationId! } },
					body: { issuer: bifrostIssuer.trim() },
				},
			);
			if (error || !discovered) {
				setBifrostDiscoveryError(
					"Could not verify this issuer. Check the URL or turn off Bifrost Client Identity to use an app registration.",
				);
				return;
			}

			setData((current) => ({
				...current,
				client_id: discovered.client_id,
				client_secret: "",
				authorization_url: discovered.authorization_url,
				token_url: discovered.token_url,
			}));
			setBifrostRedirectUri(discovered.redirect_uri);
		} catch {
			setBifrostDiscoveryError(
				"Could not verify this issuer. Check the URL or turn off Bifrost Client Identity to use an app registration.",
			);
		} finally {
			setIsDiscoveringBifrostIdentity(false);
		}
	};

	const isAuthCode = data.oauth_flow_type === "authorization_code";
	const isWorkloadIdentity = data.oauth_flow_type === "workload_identity";
	const canUseBifrostClientIdentity =
		isAuthCode &&
		personalOAuthEnabled &&
		Boolean(integrationId) &&
		(!isEditMode ||
			!computedInitial.client_id ||
			initialUsesBifrostClientIdentity);
	const redirectUris = usesBifrostClientIdentity
		? [bifrostRedirectUri ?? personalRedirectUri]
		: [redirectUri, personalOAuthEnabled ? personalRedirectUri : null];
	const registeredUris = redirectUris.filter((uri): uri is string =>
		Boolean(uri),
	);
	const workloadIdentityHelp =
		"Authentication is handled by your workflow’s provider SDK using a configured runtime identity. Configure identity trust and permissions externally. Bifrost does not obtain or refresh tokens in this mode.";
	const isEntra =
		data.oauth_flow_type === "client_credentials" &&
		clientAuthentication === "entra";
	const changeAuthentication = (
		authentication: typeof clientAuthentication,
	) => {
		setClientAuthentication(authentication);
		setFileIssues({});
		setSubmitError(null);
		setIdentitySourceError(null);
		let settings: Partial<OAuthProviderData> = {};
		if (authentication === "entra") {
			settings = {
				signing_algorithm: "PS256",
				key_id: "",
				assertion_audience: "",
				audience: "",
				token_url: computedInitial.entra_object_id
					? computedInitial.token_url
					: "",
				scopes: computedInitial.entra_object_id
					? computedInitial.scopes
					: "https://graph.microsoft.com/.default",
				entra_object_id: computedInitial.entra_object_id ?? null,
			};
		} else if (isEntra) {
			settings = {
				token_url: computedInitial.token_url,
				scopes: computedInitial.scopes,
				signing_algorithm: computedInitial.signing_algorithm,
				audience: computedInitial.audience,
				key_id: computedInitial.key_id,
				assertion_audience: computedInitial.assertion_audience,
			};
		}
		setData({
			...data,
			certificate_draft_id: null,
			certificate: computedInitial.certificate,
			entra_object_id: null,
			assertion_source_id:
				authentication === "workload_jwt"
					? data.assertion_source_id
					: null,
			client_secret: "",
			private_key: "",
			...settings,
		});
	};
	const savedObjectId =
		computedInitial.client_id === data.client_id &&
		computedInitial.token_url === data.token_url
			? computedInitial.entra_object_id
			: null;
	const needsObjectId =
		isEntra &&
		!savedObjectId &&
		manualRegistration === data.client_id + "|" + data.token_url;
	const generateCertificate = async () => {
		setGenerating(true);
		onGeneratingChange?.(true);
		setSubmitError(null);
		try {
			const { data: draft, error } = await apiClient.POST(
				"/api/oauth/certificate-drafts",
			);
			if (error || !draft) throw new Error();
			setData((current) => ({
				...current,
				certificate: draft.certificate,
				certificate_draft_id: draft.draft_id,
				private_key: "",
			}));
			setFileIssues({});
		} catch {
			setSubmitError("Could not generate a certificate. Try again.");
		} finally {
			setGenerating(false);
			onGeneratingChange?.(false);
		}
	};
	const isPrivateKeyJwt =
		data.oauth_flow_type === "client_credentials" &&
		(clientAuthentication === "private_key_jwt" || isEntra);

	const tokenUrlField = showEndpoints && (
		<div className="space-y-2">
			<OAuthFieldLabel
				htmlFor="token_url"
				help="The HTTPS token endpoint published by your provider. Bifrost sends token requests here."
			>
				{isAssertionAuthentication ? "Token Endpoint" : "Token URL *"}
			</OAuthFieldLabel>
			<Input
				id="token_url"
				value={data.token_url}
				onChange={(e) =>
					setData({
						...data,
						token_url: e.target.value,
					})
				}
				placeholder="https://provider.com/oauth/token"
				pattern="https://.*"
				required

				readOnly={isAssertionAuthentication}
				disabled={disabled}
			/>
			{usesBifrostClientIdentity && (
				<p className="text-xs leading-5 text-muted-foreground">
					To use each organization’s mapping, replace the tenant in
					both URLs with <code>{"{entity_id}"}</code>.
				</p>
			)}
		</div>
	);
	return (
		<form
			id={formId}
			onSubmit={handleSubmit}
			className="space-y-4"
			data-testid="oauth-provider-editor"
		>
			{registeredUris.length > 0 && isAuthCode && (
				<Alert className="border-[var(--bf-info)]/20 bg-[var(--bf-info-soft)]/60 text-foreground">
					<Info className="h-4 w-4 text-[var(--bf-info)]" />
					<AlertDescription>
						<div className="space-y-3">
							{registeredUris.map((uri) => (
								<div key={uri} className="space-y-1">
									<p className="text-sm font-semibold leading-6">
										{uri === personalRedirectUri
											? "Personal Redirect URI"
											: registeredUris.length > 1
												? "Shared Redirect URI"
												: "Your Redirect URI"}
									</p>
									<div className="flex items-start gap-2">
										<code className="min-w-0 flex-1 rounded-[var(--bf-radius-control)] border border-border/70 bg-background px-2.5 py-2 text-xs leading-5 [overflow-wrap:anywhere]">
											{uri}
										</code>
										<Button
											type="button"
											variant="outline"
											size="icon-lg"
											onClick={() =>
												handleCopyRedirectUri(uri)
											}
											className="shrink-0"
											aria-label={
												copiedRedirect === uri
													? "Redirect URI copied"
													: uri ===
														  personalRedirectUri
														? "Copy personal redirect URI"
														: "Copy redirect URI"
											}
										>
											{copiedRedirect === uri ? (
												<Check className="h-4 w-4" />
											) : (
												<Copy className="h-4 w-4" />
											)}
										</Button>
									</div>
								</div>
							))}
							{copyError ? (
								<Alert variant="destructive" className="py-2">
									<AlertDescription>
										{copyError}
									</AlertDescription>
								</Alert>
							) : null}
							<p className="text-xs leading-5 text-muted-foreground">
								{usesBifrostClientIdentity
									? "Bifrost registers this redirect URI for personal connections."
									: "Add the redirect URIs shown here to your OAuth app before continuing."}
							</p>
						</div>
					</AlertDescription>
				</Alert>
			)}

			{(flowTypeSwitchable ||
				data.oauth_flow_type === "client_credentials") && (
				<div
					className={
						flowTypeSwitchable &&
						data.oauth_flow_type === "client_credentials"
							? "grid gap-4 md:grid-cols-2"
							: undefined
					}
				>
					{flowTypeSwitchable && (
						<div className="space-y-2">
							<OAuthFieldLabel
								htmlFor="oauth_flow_type"
								help="Use Client Credentials for an app acting on its own. Authorization Code lets a user grant access. Workload Identity uses the runtime’s provider SDK."
							>
								OAuth Flow Type *
							</OAuthFieldLabel>
							<Select
								value={data.oauth_flow_type}
								onValueChange={(value) => {
									const oauthFlowType =
										value as OAuthFlowType;
									setData({
										...data,
										oauth_flow_type: oauthFlowType,
										certificate_draft_id: null,
										certificate:
											computedInitial.certificate,
										entra_object_id: null,
										...(isEntra
											? {
													token_url:
														computedInitial.entra_object_id
															? ""
															: computedInitial.token_url,
													scopes: computedInitial.entra_object_id
														? ""
														: computedInitial.scopes,
												}
											: {}),
										private_key: "",
										token_endpoint_auth_method:
											"client_secret_post",
										assertion_source_id:
											oauthFlowType ===
											"client_credentials"
												? data.assertion_source_id
												: null,
									});
									if (
										oauthFlowType !== "client_credentials"
									) {
										setClientAuthentication(
											"client_secret",
										);
										setFileIssues({});
										setSubmitError(null);
										setIdentitySourceError(null);
									}
									if (
										oauthFlowType !== "authorization_code"
									) {
										clearDiscoveredClient();
										setUsesBifrostClientIdentity(false);
										setBifrostDiscoveryError(null);
									}
								}}
								disabled={disabled || generating}
							>
								<SelectTrigger
									id="oauth_flow_type"
									className="w-full"
								>
									<SelectValue />
								</SelectTrigger>
								<SelectContent>
									<SelectItem value="authorization_code">
										Authorization Code (Interactive)
									</SelectItem>
									<SelectItem value="client_credentials">
										Client Credentials (Service-to-Service)
									</SelectItem>
									{allowWorkloadIdentity && (
										<SelectItem value="workload_identity">
											SDK-Managed Workload Identity
										</SelectItem>
									)}
								</SelectContent>
							</Select>
							{data.oauth_flow_type !== "client_credentials" && (
								<p className="text-xs leading-5 text-muted-foreground">
									{isWorkloadIdentity
										? "The workflow provider SDK uses the Bifrost host runtime identity."
										: "Requires user authorization. Use for delegated permissions."}
								</p>
							)}
						</div>
					)}
					{data.oauth_flow_type === "client_credentials" && (
						<div className="space-y-2">
							<OAuthFieldLabel
								htmlFor="client_authentication"
								help="Use Client Secret for a shared secret, Microsoft Entra Certificate for automatic renewal in Azure, Private Key JWT for other signing keys, or Workload JWT for an identity managed by this deployment."
							>
								Client Authentication
							</OAuthFieldLabel>
							<Select
								value={clientAuthentication}
								onValueChange={(value) =>
									changeAuthentication(
										value as typeof clientAuthentication,
									)
								}
								disabled={disabled || generating}
							>
								<SelectTrigger
									id="client_authentication"
									className="w-full"
								>
									<SelectValue />
								</SelectTrigger>
								<SelectContent position="popper" align="start">
									<SelectItem value="client_secret">
										Client Secret
									</SelectItem>
									{integrationId && (
										<SelectItem value="entra">
											Microsoft Entra Certificate
										</SelectItem>
									)}
									<SelectItem value="private_key_jwt">
										Private Key JWT (Certificate or Key
										Pair)
									</SelectItem>
									<SelectItem
										value="workload_jwt"
										disabled={
											!canSelectAssertionAuthentication
										}
									>
										Workload JWT
									</SelectItem>
								</SelectContent>
							</Select>
							{isAssertionAuthentication && (
								<p className="text-xs leading-5 text-muted-foreground">
									Bifrost verifies this deployment-managed
									identity before saving the connection.
								</p>
							)}
							{!canSelectAssertionAuthentication &&
								!isPrivateKeyJwt &&
								(assertionSourcesQuery.isLoading ? (
									<p className="text-sm text-muted-foreground">
										Loading identity sources…
									</p>
								) : assertionSourcesQuery.isError ? (
									<Alert variant="destructive">
										<AlertDescription>
											Could not load identity sources.
											Client Secret remains available; try
											again before switching
											authentication methods.
										</AlertDescription>
									</Alert>
								) : (
									<p className="text-xs leading-5 text-muted-foreground">
										No workload identities are available for
										this connection.
									</p>
								))}
							{!isAssertionAuthentication &&
								!isPrivateKeyJwt &&
								quickAddWorkloadIdentity}
						</div>
					)}
				</div>
			)}
			{isWorkloadIdentity && (
				<Alert className="border-[var(--bf-info)]/20 bg-[var(--bf-info-soft)]/60 text-foreground">
					<Info className="h-4 w-4 text-[var(--bf-info)]" />
					<AlertDescription className="flex items-start gap-2">
						<span>SDK Managed</span>
						<TooltipProvider>
							<Tooltip>
								<TooltipTrigger asChild>
									<Button
										type="button"
										variant="ghost"
										size="icon"
										className="size-6 shrink-0"
										aria-label={workloadIdentityHelp}
									>
										<Info className="size-4" />
									</Button>
								</TooltipTrigger>
								<TooltipContent>
									{workloadIdentityHelp}
								</TooltipContent>
							</Tooltip>
						</TooltipProvider>
					</AlertDescription>
				</Alert>
			)}
			{isWorkloadIdentity && isEditMode && (
				<Alert variant="destructive">
					<AlertDescription>
						Switching to SDK-Managed Workload Identity removes this
						connection’s stored OAuth credentials. Workflows must
						use their provider SDK.
					</AlertDescription>
				</Alert>
			)}

			{canUseBifrostClientIdentity && (
				<div className="space-y-3 rounded-lg border border-border/70 p-4">
					<div className="flex items-center justify-between gap-4">
						<div className="space-y-1">
							<Label htmlFor="bifrost-client-identity">
								Use Bifrost Client Identity
							</Label>
							<p className="text-xs leading-5 text-muted-foreground">
								Bifrost can supply the client ID if the provider
								supports discovery. Turn this off to use an app
								registration.
							</p>
						</div>
						<Switch
							id="bifrost-client-identity"
							checked={usesBifrostClientIdentity}
							onCheckedChange={(enabled) => {
								setUsesBifrostClientIdentity(enabled);
								setBifrostDiscoveryError(null);
								if (!enabled) clearDiscoveredClient();
							}}
							disabled={disabled || isDiscoveringBifrostIdentity}
						/>
					</div>
					{usesBifrostClientIdentity && (
						<div className="space-y-3">
							<div className="space-y-2">
								<Label htmlFor="bifrost-issuer">
									Issuer URL
								</Label>
								<Input
									id="bifrost-issuer"
									value={bifrostIssuer}
									onChange={(event) => {
										setBifrostIssuer(event.target.value);
										clearDiscoveredClient();
									}}
									placeholder="https://issuer.example.com"
									inputMode="url"
									disabled={
										disabled || isDiscoveringBifrostIdentity
									}
									className="h-11"
								/>
							</div>
							<Button
								type="button"
								variant="outline"
								onClick={() =>
									void handleDiscoverBifrostClientIdentity()
								}
								disabled={
									disabled || isDiscoveringBifrostIdentity
								}
							>
								{isDiscoveringBifrostIdentity
									? "Discovering..."
									: "Discover Bifrost Client Identity"}
							</Button>
							{hasBifrostClientId &&
								data.authorization_url &&
								data.token_url && (
									<p className="text-sm text-success">
										Bifrost Client Identity is ready.
									</p>
								)}
							{bifrostDiscoveryError && (
								<p
									role="alert"
									className="text-sm text-destructive"
								>
									{bifrostDiscoveryError}
								</p>
							)}
						</div>
					)}
				</div>
			)}

			{isAssertionAuthentication && (
				<div className="space-y-2">
					<Label htmlFor="assertion_source_id">Identity Source</Label>
					<Select
						value={data.assertion_source_id ?? undefined}
						onValueChange={(sourceId) => {
							const source = assertionSources.find(
								(item) => item.id === sourceId,
							);
							if (!source) return;
							setIdentitySourceError(null);
							setData({
								...data,
								assertion_source_id: source.id,
								assertion_source_name: source.name,
								client_id: source.client_id,
								token_url: source.token_endpoint,
								scopes: source.scope,
							});
						}}
						disabled={disabled || assertionSourcesQuery.isLoading}
					>
						<SelectTrigger
							id="assertion_source_id"
							className="w-full"
						>
							<SelectValue placeholder="Select an identity source" />
						</SelectTrigger>
						<SelectContent>
							{sourceUnavailable && (
								<SelectItem
									value={data.assertion_source_id!}
									disabled
								>
									Identity Source Unavailable —{" "}
									{data.assertion_source_name ??
										data.assertion_source_id}
								</SelectItem>
							)}
							{assertionSources.map((source) => (
								<SelectItem key={source.id} value={source.id}>
									{source.name}
								</SelectItem>
							))}
						</SelectContent>
					</Select>
					{quickAddWorkloadIdentity}
					{identitySourceError && (
						<p role="alert" className="text-sm text-destructive">
							{identitySourceError}
						</p>
					)}
					{sourceUnavailable && (
						<Alert variant="destructive">
							<AlertDescription>
								Identity Source Unavailable. The saved source is
								no longer available from this deployment. Select
								an authorized source before verifying the
								connection.
							</AlertDescription>
						</Alert>
					)}
					{assertionSourcesQuery.isError && (
						<Alert variant="destructive">
							<AlertDescription>
								Could not load identity sources. Keep this form
								open and try again after the deployment
								configuration is available.
							</AlertDescription>
						</Alert>
					)}
				</div>
			)}

			{!usesBifrostClientIdentity && (
				<div className="grid gap-4 md:grid-cols-2">
					<div className="space-y-2">
						<OAuthFieldLabel
							htmlFor="client_id"
							help={
								isEntra
									? "In Microsoft Entra, open App registrations, select your app, and copy Application (client) ID from Overview."
									: "The application identifier issued when you registered this client with your provider."
							}
						>
							{isWorkloadIdentity
								? "Client ID (optional)"
								: isAssertionAuthentication
									? "Client ID"
									: "Client ID *"}
						</OAuthFieldLabel>
						<Input
							id="client_id"
							value={data.client_id}
							onChange={(e) =>
								setData({
									...data,
									client_id: isEntra
										? e.target.value.trim()
										: e.target.value,
									entra_object_id: null,
								})
							}
							placeholder={
								isEntra
									? "Application (client) ID"
									: "Registered client ID"
							}
							required={!isWorkloadIdentity}

							readOnly={isAssertionAuthentication}
							disabled={disabled}
						/>
					</div>

					{isPrivateKeyJwt && !isEntra && tokenUrlField}
					{isEntra && (
						<div className="space-y-2">
							<OAuthFieldLabel
								htmlFor="directory"
								help="On the app registration’s Overview page, copy Directory (tenant) ID. Bifrost uses it to build the token URL for your tenant."
							>
								Directory (Tenant) ID *
							</OAuthFieldLabel>
							<Input
								required
								id="directory"

								disabled={disabled}
								placeholder="Directory (tenant) ID"
								value={data.token_url.split("/")[3] ?? ""}
								onChange={(e) =>
									setData({
										...data,
										entra_object_id: null,
										token_url:
											"https://login.microsoftonline.com/" +
											e.target.value.trim() +
											"/oauth2/v2.0/token",
									})
								}
							/>
						</div>
					)}
					{data.oauth_flow_type === "authorization_code" && (
						<TokenEndpointAuth
							method={
								data.token_endpoint_auth_method ===
								"private_key_jwt"
									? "client_secret_post"
									: (data.token_endpoint_auth_method ??
										"client_secret_post")
							}
							disabled={
								disabled ||
								(isEditMode &&
									computedInitial.token_endpoint_auth_method ===
										"none")
							}
							allowPublic={
								!isEditMode ||
								computedInitial.token_endpoint_auth_method ===
									"none"
							}
							onChange={(method) =>
								setData({
									...data,
									token_endpoint_auth_method: method,
									client_secret:
										method === "none"
											? ""
											: data.client_secret,
								})
							}
						/>
					)}
					{!isPrivateKeyJwt &&
						!isWorkloadIdentity &&
						!isAssertionAuthentication &&
						(data.oauth_flow_type !== "authorization_code" ||
							data.token_endpoint_auth_method !== "none") && (
							<div className="space-y-2">
								<OAuthFieldLabel
									htmlFor="client_secret"
									help="Use the secret value issued by your provider. The secret ID cannot be used to sign in."
								>
									{canKeepSecret
										? "Client Secret"
										: "Client Secret *"}
								</OAuthFieldLabel>
								<Input
									id="client_secret"
									type="password"
									value={data.client_secret}
									onChange={(e) =>
										setData({
											...data,
											client_secret: e.target.value,
										})
									}
									placeholder={
										canKeepSecret
											? "Leave empty to keep existing..."
											: "Enter the client secret"
									}
									required={!canKeepSecret}
									disabled={disabled}
									className="h-11"
								/>
								{isAuthCode && !canKeepSecret && (
									<p className="text-xs leading-5 text-muted-foreground">
										For an app without a secret, select
										Public Client (PKCE).
									</p>
								)}
							</div>
						)}
				</div>
			)}

			{isWorkloadIdentity && (
				<div className="space-y-2">
					<Label htmlFor="tenant_id">Tenant ID</Label>
					<Input
						id="tenant_id"
						value={data.tenant_id ?? ""}
						onChange={(e) =>
							setData({ ...data, tenant_id: e.target.value })
						}
						placeholder="tenant-id"

						disabled={disabled}
					/>
				</div>
			)}
			{isAuthCode && showEndpoints && (
				<div className="space-y-2">
					<OAuthFieldLabel
						htmlFor="authorization_url"
						help="The HTTPS authorization endpoint where your provider asks the user to grant access."
					>
						Authorization URL *
					</OAuthFieldLabel>
					<Input
						id="authorization_url"
						value={data.authorization_url ?? ""}
						onChange={(e) =>
							setData({
								...data,
								authorization_url: e.target.value,
							})
						}
						placeholder="https://provider.com/oauth/authorize"
						pattern="https://.*"
						required

						disabled={disabled}
					/>
				</div>
			)}

			{!isWorkloadIdentity && !isEntra && (
				<div
					className={
						isPrivateKeyJwt
							? "grid gap-4 md:grid-cols-2"
							: "space-y-4"
					}
				>
					{!isPrivateKeyJwt && tokenUrlField}
					{!isAssertionAuthentication && (
						<div className="space-y-2">
							<OAuthFieldLabel
								htmlFor="audience"
								help="The target API identifier sent with token requests. Leave blank unless your provider requires it."
							>
								{usesBifrostClientIdentity
									? "OAuth Resource URL (Optional)"
									: "Audience"}
							</OAuthFieldLabel>
							<Input
								id="audience"
								value={data.audience ?? ""}
								onChange={(e) =>
									setData({
										...data,
										audience: e.target.value,
									})
								}
								placeholder="https://api.example.com"

								disabled={disabled}
							/>
							{!isPrivateKeyJwt && (
								<p className="text-xs leading-5 text-muted-foreground">
									{usesBifrostClientIdentity
										? "Optional target API resource URL sent with token requests."
										: "Target API identifier sent with token requests. Required by some providers."}
								</p>
							)}
						</div>
					)}

					<div className="space-y-2">
						<OAuthFieldLabel
							htmlFor="scopes"
							help="Permissions to request for this API. Separate values with spaces or commas. Leave blank to request the provider’s defaults."
						>
							{isAssertionAuthentication
								? "Scope"
								: isPrivateKeyJwt
									? "Scopes"
									: "Scopes (comma or space separated)"}
						</OAuthFieldLabel>
						<Textarea
							id="scopes"
							value={data.scopes}
							onChange={(e) =>
								setData({ ...data, scopes: e.target.value })
							}
							placeholder="read write"
							rows={
								isAssertionAuthentication || isPrivateKeyJwt
									? 1
									: 2
							}
							className={isPrivateKeyJwt ? "min-h-10" : undefined}
							readOnly={isAssertionAuthentication}
							disabled={disabled}
						/>
						{!isAssertionAuthentication && !isPrivateKeyJwt && (
							<p className="text-xs leading-5 text-muted-foreground">
								OAuth permissions to request. Leave empty for
								default scopes.
							</p>
						)}
					</div>
				</div>
			)}
			{isPrivateKeyJwt && (
				<div className="space-y-4">
					{needsObjectId && (
						<div className="space-y-2">
							<OAuthFieldLabel
								htmlFor="app-object"
								help="Use the Object ID from App registrations → Overview. The enterprise application has a different Object ID."
							>
								Application Object ID *
							</OAuthFieldLabel>
							<Input
								id="app-object"
								autoFocus
								required
								disabled={disabled}
								value={data.entra_object_id ?? ""}
								onChange={(e) =>
									setData({
										...data,
										entra_object_id: e.target.value.trim(),
									})
								}
								placeholder="Object ID from App registrations → Overview"
								className="h-11"
							/>
							<p className="text-xs text-muted-foreground">
								Bifrost could not look up the application. Copy
								its Object ID from App registrations → Overview
								to enable renewal.
							</p>
						</div>
					)}

					<OAuthCertificateFields
						key={clientAuthentication}
						data={data}
						setData={setData}
						savedCertificate={computedInitial.certificate}
						isEntra={isEntra}
						canGenerate={Boolean(integrationId)}
						generating={generating}
						disabled={disabled}
						onGenerate={generateCertificate}
						setFileIssues={setFileIssues}
						setSubmitError={setSubmitError}
					/>
				</div>
			)}
			{submitError && (
				<Alert variant="destructive">
					<AlertDescription>{submitError}</AlertDescription>
				</Alert>
			)}
		</form>
	);
}
