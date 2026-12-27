/**
 * MCPServerForm — discovery-first new server form (mockup §3).
 *
 * Workflow:
 *   1. Admin enters display name + server URL.
 *   2. Clicks "Discover OAuth metadata" → backend fetches the
 *      ``/.well-known/oauth-*`` documents and returns the merged metadata.
 *   3. Discovered fields render read-only in a panel; the admin can flip a
 *      toggle to edit them manually if discovery returned wrong values.
 *   4. Save → POST /api/mcp-servers with the discovery payload.
 *
 * The redirect URL is Bifrost-managed (deterministic per deployment) and
 * shown read-only. The backend computes the canonical value; the frontend
 * just displays whatever the server returned on the public response.
 */

import { useEffect, useId, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import * as z from "zod";
import { Loader2, Search, AlertCircle } from "lucide-react";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
	Form,
	FormControl,
	FormDescription,
	FormField,
	FormItem,
	FormLabel,
	FormMessage,
} from "@/components/ui/form";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { ConnectionFieldEditor } from "@/components/connections/ConnectionFieldEditor";
import { MCPServerScopePicker } from "./MCPServerScopePicker";
import { $api, apiClient } from "@/lib/api-client";
import type { components } from "@/lib/v1";
import { toast } from "sonner";

const formSchema = z.object({
	name: z.string().min(1, "Display name is required").max(255),
	server_url: z
		.string()
		.min(1, "Server URL is required")
		.url("Must be a valid URL"),
});

type FormValues = z.infer<typeof formSchema>;
type ConnectionField = components["schemas"]["ConnectionField"];

type OAuthFlowType = "authorization_code" | "client_credentials";

interface DiscoveredMetadata {
	authorization_endpoint?: string;
	token_endpoint?: string;
	authorization_url?: string;
	token_url?: string;
	issuer?: string;
	audience?: string;
	resource?: string;
	scopes_supported?: string[];
	scopes?: string[] | string;
	grant_types_supported?: string[];
	authorization_server_metadata?: {
		issuer?: string;
		authorization_endpoint?: string;
		token_endpoint?: string;
		grant_types_supported?: string[];
		scopes_supported?: string[];
	};
	protected_resource_metadata?: {
		scopes_supported?: string[];
		resource?: string;
	};
	[key: string]: unknown;
}

function readMetadata(metadata: DiscoveredMetadata) {
	const issuer =
		metadata.authorization_server_metadata?.issuer ?? metadata.issuer ?? "";
	const authorization_url =
		metadata.authorization_server_metadata?.authorization_endpoint ??
		metadata.authorization_endpoint ??
		metadata.authorization_url ??
		"";
	const token_url =
		metadata.authorization_server_metadata?.token_endpoint ??
		metadata.token_endpoint ??
		metadata.token_url ??
		"";
	const audience = metadata.audience ?? "";
	const advertisedScopes = [
		metadata.protected_resource_metadata?.scopes_supported,
		metadata.authorization_server_metadata?.scopes_supported,
		metadata.scopes_supported,
		metadata.scopes,
	]
		.flatMap((scopes) =>
			Array.isArray(scopes)
				? scopes
				: typeof scopes === "string"
					? scopes.split(/[\s,]+/)
					: [],
		)
		.filter(
			(scope): scope is string =>
				typeof scope === "string" && Boolean(scope),
		)
		.filter((scope, index, scopes) => scopes.indexOf(scope) === index);
	return { issuer, authorization_url, token_url, audience, advertisedScopes };
}

/**
 * Detect OAuth flow type from the discovery's ``grant_types_supported``.
 * If it contains ``client_credentials`` and not ``authorization_code``,
 * default to client_credentials (forcing example: halopsa-mcp). Otherwise
 * default to authorization_code (M365, etc.).
 */
function detectFlowFromMetadata(metadata: DiscoveredMetadata): OAuthFlowType {
	const grants =
		metadata.authorization_server_metadata?.grant_types_supported ??
		metadata.grant_types_supported ??
		[];
	const hasCC = grants.includes("client_credentials");
	const hasAC = grants.includes("authorization_code");
	if (hasCC && !hasAC) return "client_credentials";
	return "authorization_code";
}

interface MCPServerFormProps {
	/** Called after a successful create. If omitted, navigates to the new server's detail page. */
	onSuccess?: (serverId: string) => void;
	/** Called when the user clicks Cancel. If omitted, navigates back to the list page. */
	onCancel?: () => void;
	onPendingChange?: (pending: boolean) => void;
}

export function MCPServerForm({
	onSuccess,
	onCancel,
	onPendingChange,
}: MCPServerFormProps = {}) {
	const fieldId = useId();
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const createServer = $api.useMutation("post", "/api/mcp-servers");
	const { data: integrations } = $api.useQuery("get", "/api/integrations");
	const [submitError, setSubmitError] = useState<string | null>(null);
	const [submitting, setSubmitting] = useState(false);
	const submitBusy = useRef(false);
	const errorRef = useRef<HTMLParagraphElement>(null);
	useEffect(() => {
		if (submitError) errorRef.current?.focus();
	}, [submitError]);

	const form = useForm<FormValues>({
		resolver: zodResolver(formSchema),
		defaultValues: { name: "", server_url: "" },
	});

	const [metadata, setMetadata] = useState<DiscoveredMetadata | null>(null);
	const [discoveryAttempted, setDiscoveryAttempted] = useState(false);
	const [discovering, setDiscovering] = useState(false);
	const [discoveryNotice, setDiscoveryNotice] = useState<string | null>(null);
	const [overrideMode, setOverrideMode] = useState(false);
	const [connectionFields, setConnectionFields] = useState<ConnectionField[]>(
		[],
	);
	const [allowPersonalConnections, setAllowPersonalConnections] =
		useState(false);

	// Manual override values — start blank, populated from metadata when shown.
	const [manualAuthUrl, setManualAuthUrl] = useState("");
	const [manualTokenUrl, setManualTokenUrl] = useState("");
	const [manualAudience, setManualAudience] = useState("");
	const [requestedScopes, setRequestedScopes] = useState<string[]>([]);

	// OAuth flow type — detected from discovery, admin can override.
	const [flowType, setFlowType] =
		useState<OAuthFlowType>("authorization_code");
	const serverUrl = form.watch("server_url");

	const clearDiscovery = () => {
		setMetadata(null);
		setDiscoveryAttempted(false);
		setDiscoveryNotice(null);
		setOverrideMode(false);
		setManualAuthUrl("");
		setManualTokenUrl("");
		setManualAudience("");
		setRequestedScopes([]);
	};

	const handleDiscover = async () => {
		const url = form.getValues("server_url");
		if (!url) {
			form.setError("server_url", {
				message: "Server URL is required to discover OAuth metadata",
			});
			return;
		}

		setDiscoveryNotice(null);
		setDiscovering(true);
		setDiscoveryAttempted(true);
		setOverrideMode(false);
		try {
			const { data, error } = await apiClient.POST(
				"/api/mcp-servers/discover",
				{ body: { server_url: url } },
			);
			if (form.getValues("server_url") !== url) return;

			if (error) {
				setDiscoveryNotice(
					"Could not discover OAuth settings. Retry discovery or enter the values manually below.",
				);
				toast.error("Discovery failed — enter values manually");
				setMetadata(null);
				setManualAuthUrl("");
				setManualTokenUrl("");
				setManualAudience("");
				setRequestedScopes([]);
				setOverrideMode(true);
				return;
			}

			const discoveredMetadata = data?.metadata as
				DiscoveredMetadata | null | undefined;
			if (!discoveredMetadata) {
				setDiscoveryNotice(
					"No OAuth settings were found. Enter them below if this server requires OAuth.",
				);
				toast.warning(
					"No OAuth metadata found — enter values manually",
				);
				setMetadata(null);
				setManualAuthUrl("");
				setManualTokenUrl("");
				setManualAudience("");
				setRequestedScopes([]);
				setOverrideMode(true);
				return;
			}

			setMetadata(discoveredMetadata);
			const parsed = readMetadata(discoveredMetadata);
			const previousIssuer = metadata
				? readMetadata(metadata).issuer
				: "";
			setManualAuthUrl(parsed.authorization_url);
			setManualTokenUrl(parsed.token_url);
			setManualAudience(parsed.audience);
			setRequestedScopes((current) =>
				previousIssuer && previousIssuer === parsed.issuer
					? current.filter((scope) =>
							parsed.advertisedScopes.includes(scope),
						)
					: [],
			);
			setFlowType(detectFlowFromMetadata(discoveredMetadata));
			toast.success("OAuth metadata discovered");
		} catch (err) {
			if (form.getValues("server_url") !== url) return;
			setDiscoveryNotice(
				"Could not discover OAuth settings. Retry discovery or enter the values manually below.",
			);
			toast.error(
				err instanceof Error
					? err.message
					: "Discovery failed — enter values manually",
			);
			setMetadata(null);
			setManualAuthUrl("");
			setManualTokenUrl("");
			setManualAudience("");
			setRequestedScopes([]);
			setOverrideMode(true);
		} finally {
			setDiscovering(false);
		}
	};

	const handleEnableOverride = () => {
		// Populate manual fields from current metadata if any, then flip to edit
		if (metadata) {
			const parsed = readMetadata(metadata);
			setManualAuthUrl(parsed.authorization_url);
			setManualTokenUrl(parsed.token_url);
			setManualAudience(parsed.audience);
		}
		setOverrideMode(true);
	};

	const onSubmit = async (values: FormValues) => {
		if (submitBusy.current || discovering) return;
		setSubmitError(null);
		// Build the discovery_metadata payload either from the discovered doc
		// or from manual overrides.
		let payload: DiscoveredMetadata | null = null;
		if (overrideMode) {
			const discovered = metadata ? readMetadata(metadata) : null;
			const endpointsChanged =
				metadata &&
				(manualAuthUrl !== discovered?.authorization_url ||
					manualTokenUrl !== discovered?.token_url);
			if (endpointsChanged) {
				const {
					authorization_server_metadata: _authorizationServerMetadata,
					issuer: _issuer,
					authorization_endpoint: _authorizationEndpoint,
					token_endpoint: _tokenEndpoint,
					authorization_url: _authorizationUrl,
					token_url: _tokenUrl,
					scopes_supported: _scopesSupported,
					scopes: _scopes,
					grant_types_supported: _grantTypesSupported,
					client_id_metadata_document_supported:
						_clientIdMetadataDocumentSupported,
					...resourceMetadata
				} = metadata;
				payload = {
					...resourceMetadata,
					authorization_endpoint: manualAuthUrl || undefined,
					token_endpoint: manualTokenUrl || undefined,
					audience: manualAudience || undefined,
					_source: "manual",
				};
			} else {
				payload = {
					...(metadata ?? {}),
					authorization_server_metadata:
						metadata?.authorization_server_metadata
							? {
									...metadata.authorization_server_metadata,
									authorization_endpoint:
										manualAuthUrl || undefined,
									token_endpoint: manualTokenUrl || undefined,
								}
							: undefined,
					authorization_endpoint: manualAuthUrl || undefined,
					token_endpoint: manualTokenUrl || undefined,
					audience: manualAudience || undefined,
					_source: "manual",
				};
			}
		} else if (metadata) {
			payload = metadata;
		}

		// Build the inline OAuth provider create payload from the
		// discovered/manual values. Only sent when we have a token_url —
		// otherwise the server is auth-less and no provider is created.
		const parsed = metadata ? readMetadata(metadata) : null;
		const tokenUrl = overrideMode
			? manualTokenUrl
			: (parsed?.token_url ?? "");
		const authUrl = overrideMode
			? manualAuthUrl
			: (parsed?.authorization_url ?? "");
		const audience = overrideMode
			? manualAudience
			: (parsed?.audience ?? "");
		const scopes = requestedScopes;

		// authorization_code requires authorization_url; if the admin chose
		// authorization_code but didn't supply one, show inline feedback.
		if (tokenUrl && flowType === "authorization_code" && !authUrl) {
			setSubmitError(
				"Authorization URL is required for authorization_code flow",
			);
			return;
		}

		const oauthProviderPayload = tokenUrl
			? {
					oauth_flow_type: flowType,
					token_url: tokenUrl,
					authorization_url:
						flowType === "authorization_code" ? authUrl : null,
					scopes,
					audience: audience || null,
				}
			: undefined;

		submitBusy.current = true;
		setSubmitting(true);
		onPendingChange?.(true);
		try {
			const result = await createServer.mutateAsync({
				body: {
					name: values.name,
					server_url: values.server_url,
					discovery_metadata: payload as Record<
						string,
						unknown
					> | null,
					oauth_provider: oauthProviderPayload as never,
					is_active: true,
					connection_fields: connectionFields,
					allow_personal_connections: allowPersonalConnections,
				},
			});

			toast.success("MCP server created");
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/mcp-servers"],
			});
			if (onSuccess) {
				onSuccess(result.id);
			} else {
				navigate(`/mcp-servers/${result.id}`);
			}
		} catch (err) {
			setSubmitError(
				err instanceof Error
					? err.message
					: "Failed to create MCP server",
			);
		} finally {
			submitBusy.current = false;
			setSubmitting(false);
			onPendingChange?.(false);
		}
	};

	const showDiscoveryPanel = discoveryAttempted && (metadata || overrideMode);
	const parsed = metadata ? readMetadata(metadata) : null;
	const sourceIntegrations = (integrations?.items ?? []).map(
		(integration) => integration.name,
	);

	return (
		<Form {...form}>
			<form
				onSubmit={(event) => void form.handleSubmit(onSubmit)(event)}
				className="flex min-h-0 min-w-0 flex-1 flex-col gap-4 [overflow-wrap:anywhere] [&_input]:min-h-11 [&_[data-slot=button]]:min-h-11"
			>
				<div className="min-h-0 overflow-y-auto">
					<fieldset
						disabled={submitting || discovering}
						className="min-w-0 space-y-6"
					>
						<FormField
							control={form.control}
							name="name"
							render={({ field }) => (
								<FormItem>
									<FormLabel>Display name</FormLabel>
									<FormControl>
										<Input
											placeholder="Microsoft 365 Copilot"
											{...field}
										/>
									</FormControl>
									<FormMessage />
								</FormItem>
							)}
						/>

						<FormField
							control={form.control}
							name="server_url"
							render={({ field }) => (
								<FormItem>
									<FormLabel>Server URL</FormLabel>
									<FormControl>
										<Input
											type="url"
											placeholder="https://example.com/mcp"
											className="font-mono text-sm"
											{...field}
											onChange={(event) => {
												if (
													event.target.value !==
													field.value
												) {
													clearDiscovery();
												}
												field.onChange(event);
											}}
										/>
									</FormControl>
									<FormDescription>
										MCP endpoint. Streamable HTTP only.
									</FormDescription>
									<FormMessage />
								</FormItem>
							)}
						/>

						<div className="flex items-center justify-between gap-4 rounded-[var(--bf-radius-surface)] border border-border/70 p-4">
							<div className="space-y-1">
								<Label htmlFor="allow-personal-connections">
									Allow Personal Connections
								</Label>
								<p className="text-sm text-muted-foreground">
									Let eligible users connect their own account
									to this server.
								</p>
							</div>
							<Switch
								id="allow-personal-connections"
								checked={allowPersonalConnections}
								onCheckedChange={setAllowPersonalConnections}
							/>
						</div>

						<ConnectionFieldEditor
							fields={connectionFields}
							onChange={setConnectionFields}
							sourceIntegrations={sourceIntegrations}
							disabled={submitting || discovering}
						/>

						<div className="flex min-w-0 flex-col items-start gap-3 sm:flex-row sm:items-center">
							<Button
								type="button"
								variant="outline"
								onClick={handleDiscover}
								disabled={discovering}
							>
								{discovering ? (
									<Loader2 className="h-4 w-4 mr-2 motion-safe:animate-spin" />
								) : (
									<Search className="h-4 w-4 mr-2" />
								)}
								Discover OAuth metadata
							</Button>
							<span className="text-xs text-muted-foreground">
								Fetches{" "}
								<code className="font-mono">
									/.well-known/oauth-authorization-server
								</code>{" "}
								and{" "}
								<code className="font-mono">
									/.well-known/oauth-protected-resource
								</code>
							</span>
						</div>

						{discoveryNotice && (
							<Alert>
								<AlertCircle className="h-4 w-4" />
								<AlertDescription>
									{discoveryNotice}
								</AlertDescription>
							</Alert>
						)}

						{showDiscoveryPanel && (
							<div className="rounded-md bg-muted/50 p-4 space-y-3 ring-1 ring-foreground/5">
								<div className="flex flex-wrap items-center justify-between gap-3">
									<div className="text-sm font-semibold">
										OAuth metadata{" "}
										{metadata && !overrideMode ? (
											<Badge
												variant="default"
												className="ml-1 bg-[var(--bf-success-soft)] text-[var(--bf-success)]"
											>
												Discovered
											</Badge>
										) : (
											<Badge
												variant="secondary"
												className="ml-1"
											>
												Manual
											</Badge>
										)}
									</div>
									{!overrideMode && metadata && (
										<Button
											type="button"
											variant="link"
											size="sm"
											onClick={handleEnableOverride}
											className="text-xs"
										>
											Override discovered values manually
										</Button>
									)}
								</div>

								<div className="space-y-2">
									<label
										htmlFor={`${fieldId}-flow`}
										className="text-xs font-medium text-muted-foreground"
									>
										OAuth flow
									</label>
									<Select
										value={flowType}
										onValueChange={(value) =>
											setFlowType(value as OAuthFlowType)
										}
										disabled={submitting || discovering}
									>
										<SelectTrigger
											id={`${fieldId}-flow`}
											className="min-h-11 w-full"
										>
											<SelectValue />
										</SelectTrigger>
										<SelectContent>
											<SelectItem
												value="authorization_code"
												className="min-h-11"
											>
												Authorization code
											</SelectItem>
											<SelectItem
												value="client_credentials"
												className="min-h-11"
											>
												Client credentials
											</SelectItem>
										</SelectContent>
									</Select>
									<p className="text-xs text-muted-foreground">
										{flowType === "client_credentials"
											? "Each org enters a client_id + secret on its connection. Bifrost exchanges those credentials for an access token directly with the vendor — no browser popup, no user sign-in."
											: "Admin clicks Connect and signs in at the vendor in a popup. Bifrost stores the resulting delegated access token."}
									</p>
								</div>

								{flowType === "authorization_code" && (
									<div className="space-y-2">
										<label
											htmlFor={`${fieldId}-auth`}
											className="text-xs font-medium text-muted-foreground"
										>
											Authorization URL
										</label>
										<Input
											id={`${fieldId}-auth`}
											readOnly={!overrideMode}
											value={
												overrideMode
													? manualAuthUrl
													: (parsed?.authorization_url ??
														"")
											}
											onChange={(e) =>
												setManualAuthUrl(e.target.value)
											}
											className="font-mono text-xs"
										/>
									</div>
								)}

								<div className="space-y-2">
									<label
										htmlFor={`${fieldId}-token`}
										className="text-xs font-medium text-muted-foreground"
									>
										Token URL
									</label>
									<Input
										id={`${fieldId}-token`}
										readOnly={!overrideMode}
										value={
											overrideMode
												? manualTokenUrl
												: (parsed?.token_url ?? "")
										}
										onChange={(e) =>
											setManualTokenUrl(e.target.value)
										}
										className="font-mono text-xs"
									/>
								</div>

								<div className="space-y-2">
									<label
										htmlFor={`${fieldId}-audience`}
										className="text-xs font-medium text-muted-foreground"
									>
										OAuth Audience (optional)
									</label>
									<Input
										id={`${fieldId}-audience`}
										readOnly={!overrideMode}
										value={
											overrideMode
												? manualAudience
												: (parsed?.audience ?? "")
										}
										onChange={(e) =>
											setManualAudience(e.target.value)
										}
										className="font-mono text-xs"
									/>
									<p className="text-xs text-muted-foreground">
										Vendor-specific audience value. This is
										not the MCP resource.
									</p>
								</div>

								<div className="space-y-2">
									<label
										htmlFor={`${fieldId}-resource`}
										className="text-xs font-medium text-muted-foreground"
									>
										MCP Resource URL
									</label>
									<Input
										id={`${fieldId}-resource`}
										readOnly
										value={serverUrl}
										className="font-mono text-xs"
									/>
									<p className="text-xs text-muted-foreground">
										The MCP endpoint is the canonical
										resource for this connection.
									</p>
								</div>

								<MCPServerScopePicker
									key={`${serverUrl}:${parsed?.issuer ?? "manual"}`}
									advertisedScopes={
										parsed?.advertisedScopes ?? []
									}
									requestedScopes={requestedScopes}
									onChange={setRequestedScopes}
									disabled={submitting || discovering}
								/>

								{/* Redirect URL is only meaningful for the authorization_code flow.
						    client_credentials is server-to-server; the vendor never redirects
						    a browser anywhere, so showing this just confuses admins. */}
								{flowType === "authorization_code" && (
									<div className="space-y-2">
										<label
											htmlFor={`${fieldId}-redirect`}
											className="text-xs font-medium text-muted-foreground flex items-center gap-2"
										>
											Redirect URL{" "}
											<Badge
												variant="default"
												className="bg-primary/10 text-primary"
											>
												Bifrost-managed
											</Badge>
										</label>
										<Input
											id={`${fieldId}-redirect`}
											readOnly
											value={`${window.location.origin}/api/mcp/oauth/callback`}
											className="font-mono text-xs"
										/>
										<p className="text-xs text-muted-foreground">
											Register this exact URL in the
											vendor's OAuth app. Same value
											across all connections of this
											server.
										</p>
									</div>
								)}
							</div>
						)}
					</fieldset>
				</div>
				{submitError && (
					<p
						ref={errorRef}
						tabIndex={-1}
						role="alert"
						className="shrink-0 text-sm text-destructive outline-none"
					>
						{submitError}
					</p>
				)}
				<div className="flex shrink-0 flex-col-reverse gap-2 pt-2 sm:flex-row sm:justify-end">
					<Button
						type="button"
						variant="outline"
						disabled={submitting}
						onClick={() => {
							if (submitBusy.current) return;
							if (onCancel) {
								onCancel();
							} else {
								navigate("/mcp-servers");
							}
						}}
					>
						Cancel
					</Button>
					<Button type="submit" disabled={submitting || discovering}>
						{submitting ? (
							<>
								<Loader2 className="h-4 w-4 mr-2 motion-safe:animate-spin" />
								Creating...
							</>
						) : submitError ? (
							"Retry creation"
						) : (
							"Create Server"
						)}
					</Button>
				</div>
			</form>
		</Form>
	);
}
