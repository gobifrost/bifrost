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
import { AsnParser, AsnSerializer } from "@peculiar/asn1-schema";
import { Certificate } from "@peculiar/asn1-x509";
import { CertificateExpiry } from "./CertificateExpiry";
import { toast } from "sonner";
import type { components } from "@/lib/v1";
import { PemFileInput } from "./PemFileInput";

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
	const [uploadExisting, setUploadExisting] = useState(false);
	const initialAuthentication = computedInitial.entra_object_id
		? "entra"
		: computedInitial.assertion_source_id
			? "workload_jwt"
			: computedInitial.token_endpoint_auth_method === "private_key_jwt"
				? "private_key_jwt"
				: "client_secret";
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
					(clientAuthentication === "workload_jwt" &&
						Boolean(data.assertion_source_id))),
		);
	}, [
		clientAuthentication,
		data.assertion_source_id,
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
	const savedObjectId =
		computedInitial.client_id === data.client_id &&
		computedInitial.token_url === data.token_url
			? computedInitial.entra_object_id
			: null;
	const needsObjectId =
		isEntra &&
		!savedObjectId &&
		manualRegistration === data.client_id + "|" + data.token_url;
	const showGenerator = !!integrationId && !uploadExisting;
	const downloadPublicKey = async (format: "pem" | "jwks") => {
		try {
			const der = Uint8Array.from(
				atob(data.certificate.replace(/-----[^-]+-----|\s/g, "")),
				(c) => c.charCodeAt(0),
			);
			const spki = AsnSerializer.serialize(
				AsnParser.parse(der, Certificate).tbsCertificate
					.subjectPublicKeyInfo,
			);
			const link = document.createElement("a");
			if (format === "pem") {
				const body = btoa(String.fromCharCode(...new Uint8Array(spki)))
					.match(/.{1,64}/g)
					?.join("\n");
				link.href =
					"data:application/x-pem-file," +
					encodeURIComponent(
						"-----BEGIN PUBLIC KEY-----\n" +
							body +
							"\n-----END PUBLIC KEY-----\n",
					);
				link.download = "bifrost-public.pem";
			} else {
				const key = await crypto.subtle.importKey(
					"spki",
					spki,
					{ name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
					true,
					["verify"],
				);
				const { kty, n, e } = await crypto.subtle.exportKey("jwk", key);
				const jwks = {
					keys: [
						{
							kty,
							n,
							e,
							use: "sig",
							alg: data.signing_algorithm,
							kid: data.key_id || undefined,
						},
					],
				};
				link.href =
					"data:application/json," +
					encodeURIComponent(JSON.stringify(jwks, null, 2));
				link.download = "bifrost-jwks.json";
			}
			link.click();
		} catch {
			setSubmitError(
				"Could not export the public key. Check the certificate and use a secure browser connection.",
			);
		}
	};
	const generateCertificate = async () => {
		setGenerating(true);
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
		}
	};
	const isPrivateKeyJwt =
		data.oauth_flow_type === "client_credentials" &&
		(clientAuthentication === "private_key_jwt" || isEntra);

	return (
		<form
			id={formId}
			onSubmit={handleSubmit}
			className="space-y-5"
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

			{flowTypeSwitchable && (
				<div className="space-y-2">
					<Label htmlFor="oauth_flow_type">OAuth Flow Type *</Label>
					<Select
						value={data.oauth_flow_type}
						onValueChange={(value) => {
							const oauthFlowType = value as OAuthFlowType;
							setData({
								...data,
								oauth_flow_type: oauthFlowType,
								private_key: "",
								token_endpoint_auth_method:
									"client_secret_post",
								assertion_source_id:
									oauthFlowType === "client_credentials"
										? data.assertion_source_id
										: null,
							});
							if (oauthFlowType !== "client_credentials") {
								setClientAuthentication("client_secret");
								setFileIssues({});
								setSubmitError(null);
								setIdentitySourceError(null);
							}
							if (oauthFlowType !== "authorization_code") {
								clearDiscoveredClient();
								setUsesBifrostClientIdentity(false);
								setBifrostDiscoveryError(null);
							}
						}}
						disabled={disabled}
					>
						<SelectTrigger
							id="oauth_flow_type"
							className="h-11 w-full rounded-[var(--bf-radius-control)]"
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
					<p className="text-xs leading-5 text-muted-foreground">
						{isWorkloadIdentity
							? "The workflow provider SDK uses the Bifrost host runtime identity."
							: isAuthCode
								? "Requires user authorization. Use for delegated permissions."
								: "No user authorization required. Use for application permissions."}
					</p>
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

			{data.oauth_flow_type === "client_credentials" && (
				<div className="space-y-2">
					<Label htmlFor="client_authentication">
						Client Authentication
					</Label>
					<Select
						value={clientAuthentication}
						onValueChange={(value) => {
							const authentication =
								value as typeof clientAuthentication;
							setClientAuthentication(authentication);
							setUploadExisting(false);
							setFileIssues({});
							setSubmitError(null);
							setIdentitySourceError(null);
							setData({
								...data,
								...(authentication === "entra"
									? {
											signing_algorithm: "PS256" as const,
											key_id: "",
											assertion_audience: "",
											audience: "",
											token_url:
												computedInitial.entra_object_id
													? computedInitial.token_url
													: "",
											scopes: computedInitial.entra_object_id
												? computedInitial.scopes
												: "https://graph.microsoft.com/.default",
										}
									: clientAuthentication === "entra"
										? {
												token_url:
													computedInitial.token_url,
												scopes: computedInitial.scopes,
												signing_algorithm:
													computedInitial.signing_algorithm,
											}
										: {}),
								certificate_draft_id: null,
								certificate: computedInitial.certificate,
								entra_object_id:
									authentication === "entra"
										? (computedInitial.entra_object_id ??
											"")
										: null,
								assertion_source_id:
									authentication !== "workload_jwt"
										? null
										: data.assertion_source_id,
								client_secret: "",
								private_key: "",
							});
						}}
						disabled={disabled || generating}
					>
						<SelectTrigger
							id="client_authentication"
							className="h-11 w-full rounded-[var(--bf-radius-control)]"
						>
							<SelectValue />
						</SelectTrigger>
						<SelectContent>
							<SelectItem value="client_secret">
								Client Secret
							</SelectItem>
							{integrationId && (
								<SelectItem value="entra">
									Microsoft Entra Certificate
								</SelectItem>
							)}
							<SelectItem value="private_key_jwt">
								Private Key JWT (Certificate or Key Pair)
							</SelectItem>
							<SelectItem
								value="workload_jwt"
								disabled={!canSelectAssertionAuthentication}
							>
								Workload JWT
							</SelectItem>
						</SelectContent>
					</Select>
					<p className="text-xs leading-5 text-muted-foreground">
						{isAssertionAuthentication
							? "Bifrost verifies this deployment-managed identity before saving the connection."
							: isPrivateKeyJwt
								? "Bifrost signs each request and renews access tokens. Workflows receive only the access token."
								: "Use the client secret registered with your provider."}
					</p>
					{!canSelectAssertionAuthentication &&
						!isPrivateKeyJwt &&
						(assertionSourcesQuery.isLoading ? (
							<p className="text-sm text-muted-foreground">
								Loading identity sources…
							</p>
						) : assertionSourcesQuery.isError ? (
							<Alert variant="destructive">
								<AlertDescription>
									Could not load identity sources. Client
									Secret remains available; try again before
									switching authentication methods.
								</AlertDescription>
							</Alert>
						) : (
							<p className="text-xs leading-5 text-muted-foreground">
								No workload identities are available for this
								connection.
							</p>
						))}
					{!isAssertionAuthentication &&
						!isPrivateKeyJwt &&
						quickAddWorkloadIdentity}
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
							className="h-11 w-full rounded-[var(--bf-radius-control)]"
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
						<Label htmlFor="client_id">
							Client ID{" "}
							{isWorkloadIdentity
								? "(optional)"
								: isAssertionAuthentication
									? ""
									: "*"}
						</Label>
						<Input
							id="client_id"
							value={data.client_id}
							onChange={(e) =>
								setData({
									...data,
									client_id: e.target.value,
									entra_object_id: null,
								})
							}
							placeholder="abc123..."
							required={!isWorkloadIdentity}
							className="h-11 font-mono text-xs"
							readOnly={isAssertionAuthentication}
							disabled={disabled}
						/>
					</div>

					{isEntra && (
						<div className="space-y-2">
							<Label htmlFor="directory">
								Directory (Tenant) ID *
							</Label>
							<Input
								required
								id="directory"
								className="h-11"
								disabled={disabled}
								placeholder="Tenant ID from Overview"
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
								<Label htmlFor="client_secret">
									Client Secret {!isEditMode && "*"}
								</Label>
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
										isEditMode
											? "Leave empty to keep existing..."
											: "Enter the client secret"
									}
									required={!isEditMode}
									disabled={disabled}
									className="h-11"
								/>
								<p className="text-xs leading-5 text-muted-foreground">
									{isEditMode
										? "Leave empty to keep the existing secret, or enter a new one to update"
										: data.oauth_flow_type ===
											  "client_credentials"
											? "Required: Client credentials flow requires a client secret"
											: "For an app without a secret, select Public Client (PKCE)."}
								</p>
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
						className="h-11 font-mono text-xs"
						disabled={disabled}
					/>
				</div>
			)}
			{isPrivateKeyJwt && (
				<div className="space-y-4">
					{needsObjectId && (
						<>
							<div className="space-y-2">
								<Label htmlFor="app-object">
									Application Object ID *
								</Label>
								<Input
									id="app-object"
									autoFocus
									required
									disabled={disabled}
									value={data.entra_object_id ?? ""}
									onChange={(e) =>
										setData({
											...data,
											entra_object_id:
												e.target.value.trim(),
										})
									}
									placeholder="Object ID from App registrations → Overview"
									className="h-11"
								/>
								<p className="text-xs text-muted-foreground">
									Bifrost could not look up the application.
									Copy its Object ID from App registrations →
									Overview to enable renewal.
								</p>
							</div>
						</>
					)}
					{isEntra && (
						<p className="text-sm text-muted-foreground">
							Bifrost automatically renews the certificate 30 days
							before expiry.
						</p>
					)}
					{integrationId && (
						<>
							<div className="rounded-lg border p-4 space-y-3">
								<div className="flex items-center justify-between gap-2">
									<span className="text-sm font-medium">
										Certificate
									</span>
									<Button
										type="button"
										size="sm"
										variant="link"
										disabled={disabled || generating}
										onClick={() => {
											setUploadExisting(!uploadExisting);
											setFileIssues({});
											setSubmitError(null);
											setData({
												...data,
												private_key: "",
												certificate_draft_id: null,
												certificate:
													computedInitial.certificate,
											});
										}}
									>
										{uploadExisting
											? "Generate Instead"
											: "Use Existing Certificate"}
									</Button>
								</div>
								{!uploadExisting && (
									<>
										{data.certificate && (
											<CertificateExpiry
												pem={data.certificate}
											/>
										)}
										<p className="text-sm text-muted-foreground">
											{!isEntra
												? data.certificate_draft_id
													? "Register the public certificate or key with your provider and save within 30 minutes. Replace it manually before expiry."
													: data.certificate
														? "Register the public certificate or key with your provider. Certificate renewal is manual."
														: data.has_private_key
															? "Your private key is saved. Generate a replacement only when you’re ready to register it."
															: "Bifrost keeps the private key encrypted. Register the public certificate or key with your provider."
												: data.certificate_draft_id
													? "Upload the .cer file in Entra under Certificates & secrets → Certificates, then verify within 30 minutes."
													: data.certificate
														? "The private key stays in Bifrost. Your current certificate remains active until a replacement is verified."
														: "Bifrost keeps the private key encrypted. Upload only the public certificate to your Entra app."}
										</p>
										<div className="flex flex-wrap gap-2">
											{data.certificate && (
												<Button
													type="button"
													variant="outline"
													asChild
												>
													<a
														download={
															isEntra
																? "bifrost.cer"
																: "bifrost.pem"
														}
														href={
															!isEntra
																? "data:application/x-pem-file," +
																	encodeURIComponent(
																		data.certificate,
																	)
																: "data:application/pkix-cert;base64," +
																	data.certificate.replace(
																		/-----[^-]+-----|\s/g,
																		"",
																	)
														}
													>
														Download Certificate
													</a>
												</Button>
											)}
											<Button
												type="button"
												variant={
													data.certificate
														? "ghost"
														: "outline"
												}
												disabled={
													disabled || generating
												}
												onClick={generateCertificate}
											>
												{generating
													? "Generating…"
													: data.certificate ||
														  data.has_private_key
														? "Generate Replacement"
														: "Generate Certificate"}
											</Button>
										</div>
									</>
								)}
							</div>
						</>
					)}
					{!showGenerator && (
						<>
							<div className="grid gap-4 md:grid-cols-2">
								<PemFileInput
									id="private_key"
									label="Private Key *"
									disabled={disabled}
									configured={data.has_private_key}
									onChange={(pem) => {
										setData((current) => ({
											...current,
											private_key: pem,
										}));
										setSubmitError(null);
									}}
									onIssue={(issue) =>
										setFileIssues((current) => ({
											...current,
											private_key: issue,
										}))
									}
								/>
								<PemFileInput
									id="certificate"
									label="Public Certificate"
									disabled={disabled}
									configured={!!data.certificate}
									onRemove={() =>
										setData((current) => ({
											...current,
											certificate: "",
										}))
									}
									onChange={(pem) =>
										setData((current) => ({
											...current,
											certificate: pem,
										}))
									}
									onIssue={(issue) =>
										setFileIssues((current) => ({
											...current,
											certificate: issue,
										}))
									}
								/>
							</div>
							{data.certificate && (
								<CertificateExpiry pem={data.certificate} />
							)}
							<p className="text-xs leading-5 text-muted-foreground">
								{isEntra
									? "Upload the private key and matching certificate registered in Entra."
									: "Add the certificate for its thumbprint and expiry date, or use a key ID under Advanced."}{" "}
								PEM files only, up to 64 KB each.
							</p>
						</>
					)}
					<details className="space-y-3">
						<summary className="cursor-pointer text-sm font-medium">
							Advanced
						</summary>
						{isEntra ? (
							<div className="space-y-2">
								<Label htmlFor="entra-scope">Scope</Label>
								<Input
									required
									id="entra-scope"
									value={data.scopes}
									disabled={disabled}
									onChange={(e) =>
										setData({
											...data,
											scopes: e.target.value,
										})
									}
								/>
								<p className="text-xs text-muted-foreground">
									Uses PS256, the certificate’s SHA-256
									thumbprint and the tenant token URL. No key
									ID is required.
								</p>
							</div>
						) : (
							<>
								{data.certificate && (
									<div className="flex gap-2 flex-wrap">
										<Button
											variant="outline"
											type="button"
											onClick={() =>
												downloadPublicKey("pem")
											}
										>
											Download Public Key
										</Button>
										<Button
											variant="outline"
											type="button"
											onClick={() =>
												downloadPublicKey("jwks")
											}
										>
											Download JWKS
										</Button>
									</div>
								)}
								<div className="grid gap-4 md:grid-cols-2">
									<div className="space-y-2">
										<Label htmlFor="signing_algorithm">
											Signing Algorithm
										</Label>
										<Select
											value={data.signing_algorithm}
											disabled={disabled}
											onValueChange={(
												value: OAuthProviderData["signing_algorithm"],
											) =>
												setData({
													...data,
													signing_algorithm: value,
												})
											}
										>
											<SelectTrigger
												id="signing_algorithm"
												className="h-11 w-full"
											>
												<SelectValue />
											</SelectTrigger>
											<SelectContent>
												<SelectItem value="RS256">
													RS256
												</SelectItem>
												<SelectItem value="PS256">
													PS256
												</SelectItem>
											</SelectContent>
										</Select>
										<p className="text-xs leading-5 text-muted-foreground">
											Use the algorithm registered with
											your provider.
										</p>
									</div>
									<div className="space-y-2">
										<Label htmlFor="key_id">Key ID</Label>
										<Input
											id="key_id"
											value={data.key_id}
											disabled={disabled}
											onChange={(event) =>
												setData({
													...data,
													key_id: event.target.value,
												})
											}
											placeholder="Provider's registered key ID"
											className="h-11 font-mono text-xs"
										/>
										<p className="text-xs leading-5 text-muted-foreground">
											Sent as the JWT kid header. A
											certificate also supplies its
											SHA-256 thumbprint.
										</p>
									</div>
								</div>
								<div className="space-y-2">
									<Label htmlFor="assertion_audience">
										Assertion Audience
									</Label>
									<Input
										id="assertion_audience"
										value={data.assertion_audience}
										disabled={disabled}
										onChange={(event) =>
											setData({
												...data,
												assertion_audience:
													event.target.value,
											})
										}
										placeholder="Defaults to the resolved token URL"
										className="h-11 font-mono text-xs"
									/>
									<p className="text-xs leading-5 text-muted-foreground">
										Override only if your provider requires
										a different assertion audience.
									</p>
								</div>
							</>
						)}
					</details>
				</div>
			)}
			{submitError && (
				<Alert variant="destructive">
					<AlertDescription>{submitError}</AlertDescription>
				</Alert>
			)}

			{isAuthCode && showEndpoints && (
				<div className="space-y-2">
					<Label htmlFor="authorization_url">
						Authorization URL *
					</Label>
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
						className="h-11 font-mono text-xs"
						disabled={disabled}
					/>
				</div>
			)}

			{!isWorkloadIdentity && !isEntra && (
				<>
					{showEndpoints && (
						<div className="space-y-2">
							<Label htmlFor="token_url">
								{isAssertionAuthentication
									? "Token Endpoint"
									: "Token URL *"}
							</Label>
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
								className="h-11 font-mono text-xs"
								readOnly={isAssertionAuthentication}
								disabled={disabled}
							/>
							{usesBifrostClientIdentity && (
								<p className="text-xs leading-5 text-muted-foreground">
									To use each organization’s mapping, replace
									the tenant in both URLs with{" "}
									<code>{"{entity_id}"}</code>.
								</p>
							)}
						</div>
					)}

					{!isAssertionAuthentication && (
						<div className="space-y-2">
							<Label htmlFor="audience">
								{usesBifrostClientIdentity
									? "OAuth Resource URL (Optional)"
									: "Audience"}
							</Label>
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
								className="h-11 font-mono text-xs"
								disabled={disabled}
							/>
							<p className="text-xs leading-5 text-muted-foreground">
								{usesBifrostClientIdentity
									? "Optional target API resource URL sent with token requests."
									: "Target API identifier sent with token requests. Required by some providers."}
							</p>
						</div>
					)}

					<div className="space-y-2">
						<Label htmlFor="scopes">
							{isAssertionAuthentication
								? "Scope"
								: "Scopes (comma or space separated)"}
						</Label>
						<Textarea
							id="scopes"
							value={data.scopes}
							onChange={(e) =>
								setData({ ...data, scopes: e.target.value })
							}
							placeholder="read write"
							rows={isAssertionAuthentication ? 1 : 2}
							className="font-mono text-xs"
							readOnly={isAssertionAuthentication}
							disabled={disabled}
						/>
						{!isAssertionAuthentication && (
							<p className="text-xs leading-5 text-muted-foreground">
								OAuth permissions to request. Leave empty for
								default scopes.
							</p>
						)}
					</div>
				</>
			)}
		</form>
	);
}
