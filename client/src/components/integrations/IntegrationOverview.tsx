import { CertificateExpiry } from "../oauth/CertificateExpiry";
import type { components } from "@/lib/v1";
import type { ComponentType } from "react";
import {
	AlertTriangle,
	CheckCircle2,
	ChevronDown,
	CircleDashed,
	Loader2,
	Pencil,
	Plus,
	RotateCw,
	Trash2,
	XCircle,
} from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
	Popover,
	PopoverContent,
	PopoverTrigger,
} from "@/components/ui/popover";
import { expiresSoon, getStatusLabel, isExpired } from "@/lib/client-types";

// Format datetime with relative time for dates within 7 days
const formatDateTime = (dateStr?: string | null) => {
	if (!dateStr) return "Never";

	// Parse the date - backend sends UTC timestamps without 'Z' suffix
	// Add 'Z' to explicitly mark it as UTC, then JavaScript will convert to local time
	const utcDateStr =
		dateStr.endsWith("Z") ||
		dateStr.includes("+") ||
		dateStr.includes("-", 10)
			? dateStr
			: `${dateStr}Z`;
	const date = new Date(utcDateStr);
	const now = new Date();
	const diffMs = date.getTime() - now.getTime();
	const diffMins = Math.floor(Math.abs(diffMs) / 60000);
	const diffHours = Math.floor(Math.abs(diffMs) / 3600000);
	const diffDays = Math.floor(Math.abs(diffMs) / 86400000);

	// For dates within 7 days, show relative time
	if (diffDays < 7) {
		// Past dates (negative diffMs) - show "X ago"
		if (diffMs < 0) {
			if (diffMins < 60) {
				return `${diffMins} minute${diffMins !== 1 ? "s" : ""} ago`;
			} else if (diffHours < 24) {
				return `${diffHours} hour${diffHours !== 1 ? "s" : ""} ago`;
			} else {
				return `${diffDays} day${diffDays !== 1 ? "s" : ""} ago`;
			}
		}

		// Future dates (positive diffMs) - show "in X"
		if (diffMs > 0) {
			if (diffMins < 60) {
				return `in ${diffMins} minute${diffMins !== 1 ? "s" : ""}`;
			} else if (diffHours < 24) {
				return `in ${diffHours} hour${diffHours !== 1 ? "s" : ""}`;
			} else {
				return `in ${diffDays} day${diffDays !== 1 ? "s" : ""}`;
			}
		}

		// Exactly now
		return "just now";
	}

	// Absolute dates for far past/future (converts to user's local timezone)
	return date.toLocaleString(undefined, {
		month: "short",
		day: "numeric",
		year: "numeric",
		hour: "numeric",
		minute: "2-digit",
	});
};

interface OAuthConfig extends Partial<
	Pick<
		components["schemas"]["OAuthConfigSummary"],
		| "certificate_renewal"
		| "certificate_expires_at"
		| "uses_private_key_jwt"
	>
> {
	status: string;
	client_id?: string;
	expires_at?: string | null;
	oauth_flow_type?: string;
	has_refresh_token?: boolean;
}

interface ConfigSchemaField {
	key: string;
	type: string;
	required?: boolean;
}

interface IntegrationData {
	name: string;
	has_oauth_config: boolean;
	oauth_config?: OAuthConfig | null;
	config_schema?: ConfigSchemaField[] | null;
	config_defaults?: Record<string, unknown> | null;
	default_entity_id?: string | null;
	entity_id_name?: string | null;
	authentication_method?: "config" | "oauth";
}

export interface IntegrationOverviewProps {
	integration: IntegrationData;
	oauthConfig: OAuthConfig | undefined | null;
	isOAuthConnected: boolean;
	isOAuthExpired: boolean | "" | null | undefined;
	isOAuthExpiringSoon: boolean | "" | null | undefined;
	canUseAuthCodeFlow: boolean | undefined;
	onOpenDefaultsDialog: () => void;
	onOAuthConnect: () => void;
	onOAuthRefresh: () => void;
	onOpenOAuthStatus?: () => void;
	onEditOAuthConfig: () => void;
	onDeleteOAuthConfig: () => void;
	onCreateOAuthConfig: () => void;
	isAuthorizePending: boolean;
	isRefreshPending: boolean;
	canRefreshDefault: boolean;
	canManageDefinitions: boolean;
	/** This provider is reserved for users' personal OAuth connections. */
	isBifrostClientIdentity?: boolean;
}

type OAuthTone = "success" | "warning" | "destructive" | "outline";

/** The default OAuth connection's one-line status: a badge plus detail. */
function oauthStatus({
	integration,
	oauthConfig,
	isOAuthConnected,
	isOAuthExpired,
	isOAuthExpiringSoon,
	canUseAuthCodeFlow,
	isBifrostClientIdentity,
}: Pick<
	IntegrationOverviewProps,
	| "integration"
	| "oauthConfig"
	| "isOAuthConnected"
	| "isOAuthExpired"
	| "isOAuthExpiringSoon"
	| "canUseAuthCodeFlow"
	| "isBifrostClientIdentity"
>): { label: string; tone: OAuthTone; detail?: string } {
	if (!integration.has_oauth_config) {
		return { label: "Not Set Up", tone: "outline" };
	}
	if (isBifrostClientIdentity) {
		return { label: "Personal Only", tone: "outline" };
	}
	if (oauthConfig?.oauth_flow_type === "workload_identity") {
		return { label: "SDK Managed", tone: "outline" };
	}
	if (isOAuthExpired) {
		if (
			isOAuthConnected &&
			oauthConfig?.uses_private_key_jwt &&
			(!oauthConfig.certificate_expires_at ||
				!isExpired(oauthConfig.certificate_expires_at))
		) {
			return {
				label: "Expired",
				tone: "warning",
				detail: "Bifrost requests a fresh access token the next time a workflow uses this connection.",
			};
		}
		return {
			label: "Expired",
			tone: "destructive",
			detail: "Token expired - reconnect required",
		};
	}
	if (isOAuthConnected) {
		// A short-lived app token can be inside the warning window from the
		// moment it is issued. Its expiry is shown alongside Connected.
		if (
			isOAuthExpiringSoon &&
			oauthConfig?.oauth_flow_type !== "client_credentials"
		) {
			return {
				label: "Expires Soon",
				tone: "warning",
				detail: "Expires soon - consider refreshing the token",
			};
		}
		if (oauthConfig?.has_refresh_token === false && canUseAuthCodeFlow) {
			return {
				label: "Connected",
				tone: "warning",
				detail: "No refresh token - reconnect manually when it expires",
			};
		}
		return { label: "Connected", tone: "success" };
	}
	if (oauthConfig?.status === "failed") {
		return { label: "Failed", tone: "destructive" };
	}
	return {
		label: oauthConfig
			? getStatusLabel(oauthConfig.status)
			: "Not Connected",
		tone: "warning",
	};
}

function formatDefaultValue(field: ConfigSchemaField, value: unknown) {
	if (value === null || value === undefined) return "\u2014";
	if (field.type === "secret")
		return "\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022";
	return typeof value === "object" ? JSON.stringify(value) : String(value);
}

const TONE_ICON: Record<OAuthTone, ComponentType<{ className?: string }>> = {
	success: CheckCircle2,
	warning: AlertTriangle,
	destructive: XCircle,
	outline: CircleDashed,
};
const TONE_TEXT: Record<OAuthTone, string> = {
	success: "text-success",
	warning: "text-warning",
	destructive: "text-destructive",
	outline: "text-muted-foreground",
};

/** "authorization_code" -> "Authorization Code". */
function flowLabel(flow?: string) {
	return (flow ?? "")
		.split("_")
		.filter(Boolean)
		.map((word) => word[0].toUpperCase() + word.slice(1))
		.join(" ");
}

/** Connect, reconnect, get a token, or retry: the one action that fixes the default connection. */
function OAuthPrimaryAction({
	canRefreshDefault,
	integration,
	oauthConfig,
	isOAuthConnected,
	isOAuthExpired,
	canUseAuthCodeFlow,
	onOAuthConnect,
	onOAuthRefresh,
	isAuthorizePending,
	isRefreshPending,
	isBifrostClientIdentity = false,
}: IntegrationOverviewProps) {
	if (!integration.has_oauth_config || !oauthConfig) return null;
	if (isBifrostClientIdentity) return null;
	if (oauthConfig.oauth_flow_type === "workload_identity") return null;
	if (canUseAuthCodeFlow) {
		return (
			<Button
				size="sm"
				variant={
					isOAuthConnected && !isOAuthExpired ? "outline" : "default"
				}
				className="min-h-11 sm:min-h-8"
				onClick={onOAuthConnect}
				disabled={isAuthorizePending}
			>
				{isAuthorizePending ? (
					<>
						<Loader2 className="size-3 animate-spin motion-reduce:animate-none" />
						Connecting...
					</>
				) : isOAuthConnected ? (
					"Reconnect default"
				) : (
					"Connect default"
				)}
			</Button>
		);
	}
	if (isOAuthConnected) return null;
	if (!canRefreshDefault) {
		return (
			<p className="text-sm text-muted-foreground">
				Manual token requests require the Secrets Reader role.
			</p>
		);
	}
	return (
		<Button
			size="sm"
			className="min-h-11 sm:min-h-8"
			onClick={onOAuthRefresh}
			disabled={isRefreshPending}
		>
			{isRefreshPending ? (
				<>
					<Loader2 className="size-3 animate-spin motion-reduce:animate-none" />
					Getting Token...
				</>
			) : oauthConfig.status === "failed" ? (
				"Retry"
			) : (
				"Get Token"
			)}
		</Button>
	);
}

/**
 * The integration's default OAuth connection and defaults as two header
 * chips. Each opens a popover with details and the actions that change it.
 */
export function IntegrationStatusChips(props: IntegrationOverviewProps) {
	const { integration, canManageDefinitions, onOpenDefaultsDialog } = props;
	const schema = integration.config_schema ?? [];
	const requiredConfiguration = schema.filter((field) => field.required);
	const hasCompleteConfiguration = requiredConfiguration.every((field) => {
		const value = integration.config_defaults?.[field.key];
		return value !== null && value !== undefined && value !== "";
	});

	if (integration.authentication_method === "config") {
		const label = hasCompleteConfiguration
			? "Configured"
			: "Needs Configuration";
		return (
			<div className="flex min-w-0 flex-wrap items-center gap-2">
				<Popover>
					<PopoverTrigger asChild>
						<Button
							variant="outline"
							size="icon-sm"
							className="size-8"
							aria-label={`Configuration: ${label}`}
							title={`Default values: ${hasCompleteConfiguration ? "configured" : "required values missing"}`}
						>
							{hasCompleteConfiguration ? (
								<CheckCircle2 className="size-4 text-success" />
							) : (
								<AlertTriangle className="size-4 text-warning" />
							)}
						</Button>
					</PopoverTrigger>
					<PopoverContent align="start" className="w-80 space-y-3">
						<div>
							<h2 className="text-sm font-medium">
								Default Configuration
							</h2>
							<p className="text-xs text-muted-foreground">
								{hasCompleteConfiguration
									? "Required default values are configured for this instance. Test the connection to verify the credentials."
									: "Some required default values are missing. An organization may still be configured through its overrides."}
							</p>
						</div>
						{canManageDefinitions && (
							<div className="border-t border-border/60 pt-3">
								<Button
									variant="outline"
									size="sm"
									className="min-h-11 sm:min-h-8"
									onClick={onOpenDefaultsDialog}
								>
									<Pencil className="size-3" />
									Configure
								</Button>
							</div>
						)}
					</PopoverContent>
				</Popover>
			</div>
		);
	}

	return (
		<div className="flex min-w-0 flex-wrap items-center gap-2">
			<DefaultsStatusChip {...props} />
		</div>
	);
}

function certificateRenewalLabel(renewal: OAuthConfig["certificate_renewal"]) {
	if (!renewal) return "Manual Certificate Renewal";
	switch (renewal.status) {
		case "registering":
			return "Registering Replacement Certificate";
		case "verifying":
			return "Verifying Replacement Certificate";
		case "failed":
			return "Certificate Renewal Failed";
		case "scheduled":
			return renewal.renew_at
				? "Automatic Renewal · " +
						new Date(renewal.renew_at).toLocaleDateString(
							undefined,
							{ dateStyle: "medium" },
						)
				: "Automatic Renewal";
	}
}

function DefaultsStatusChip(props: IntegrationOverviewProps) {
	const {
		integration,
		oauthConfig,
		isOAuthConnected,
		isRefreshPending,
		canManageDefinitions,
		onOAuthRefresh,
		onEditOAuthConfig,
		onDeleteOAuthConfig,
		onCreateOAuthConfig,
		onOpenDefaultsDialog,
	} = props;
	const status = oauthStatus(props);
	const StatusIcon = TONE_ICON[status.tone];
	const schema = integration.config_schema ?? [];
	const setDefaults = schema.filter((field) => {
		const value = integration.config_defaults?.[field.key];
		return value !== null && value !== undefined;
	}).length;
	const entityLabel = integration.entity_id_name || "Entity ID";
	const renewal = oauthConfig?.certificate_renewal;
	const certificateExpiry = oauthConfig?.certificate_expires_at;
	const renewalFailure = renewal?.status === "failed";
	const warning = renewalFailure
		? "Renewal Failed"
		: certificateExpiry && isExpired(certificateExpiry)
			? "Certificate Expired"
			: certificateExpiry &&
				  !renewal &&
				  expiresSoon(certificateExpiry, 30 * 24 * 60)
				? "Certificate Expires Soon"
				: null;
	const connectedFor =
		isOAuthConnected && oauthConfig?.expires_at && status.tone === "success"
			? ` · expires ${formatDateTime(oauthConfig.expires_at)}`
			: "";
	return (
		<>
			<Popover
				onOpenChange={(open) => {
					if (open && renewal) props.onOpenOAuthStatus?.();
				}}
			>
				<PopoverTrigger asChild>
					<Button
						variant="outline"
						size="sm"
						className="min-h-11 sm:min-h-8"
						aria-label={`${props.isBifrostClientIdentity ? "OAuth" : "Default OAuth"}: ${status.label}${warning ? ", " + warning : ""}`}
					>
						<StatusIcon
							className={`size-4 ${TONE_TEXT[status.tone]}`}
						/>
						<span>
							OAuth: {status.label}
							{warning ? (
								<span className="text-warning">
									{" "}
									· {warning}
								</span>
							) : (
								<span className="text-muted-foreground">
									{connectedFor}
								</span>
							)}
						</span>
						<ChevronDown className="size-3 opacity-60" />
					</Button>
				</PopoverTrigger>
				<PopoverContent
					align="start"
					className="w-[min(24rem,calc(100vw-2rem))] gap-3"
				>
					<div className="flex items-start justify-between gap-2">
						<div>
							<h2 className="text-sm font-medium">
								{props.isBifrostClientIdentity
									? "Personal OAuth"
									: "Default OAuth"}
							</h2>
							<p className="text-xs text-muted-foreground">
								{props.isBifrostClientIdentity
									? "Each person signs in under User Settings → Connections."
									: "Fallback for organizations without their own connection."}
							</p>
						</div>
						<Badge variant={status.tone}>{status.label}</Badge>
					</div>
					{integration.has_oauth_config && oauthConfig ? (
						<dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
							<dt className="text-muted-foreground">Flow</dt>
							<dd>{flowLabel(oauthConfig.oauth_flow_type)}</dd>
							{oauthConfig.uses_private_key_jwt && (
								<>
									<dt className="text-muted-foreground">
										Authentication
									</dt>
									<dd>
										{renewal
											? "Microsoft Entra Certificate"
											: "Private Key JWT"}
									</dd>
								</>
							)}
							{oauthConfig.oauth_flow_type !==
								"workload_identity" &&
								oauthConfig.expires_at && (
									<>
										<dt className="text-muted-foreground">
											{status.label === "Expired"
												? "Token Expired"
												: "Token Expires"}
										</dt>
										<dd>
											{formatDateTime(
												oauthConfig.expires_at,
											)}
										</dd>
									</>
								)}
						</dl>
					) : (
						<p className="text-sm text-muted-foreground">
							Add OAuth settings when this integration needs
							default authentication.
						</p>
					)}
					{(certificateExpiry || renewal) && (
						<div className="space-y-1.5 border-t border-border/60 pt-3">
							<div className="flex items-start gap-2 text-sm font-medium">
								{renewalFailure ? (
									<AlertTriangle
										className="mt-0.5 size-4 shrink-0 text-destructive"
										aria-hidden="true"
									/>
								) : (
									<RotateCw
										className="mt-0.5 size-4 shrink-0 text-muted-foreground"
										aria-hidden="true"
									/>
								)}
								<span
									className={
										renewalFailure
											? "text-destructive"
											: undefined
									}
								>
									{certificateRenewalLabel(renewal)}
								</span>
							</div>
							{renewal?.last_renewed_at && (
								<p className="text-sm text-muted-foreground">
									Last renewed{" "}
									{new Date(
										renewal.last_renewed_at,
									).toLocaleDateString(undefined, {
										dateStyle: "medium",
									})}
									.
								</p>
							)}
							{renewal?.error && (
								<p className="text-sm text-destructive">
									{renewal.error}
								</p>
							)}
							{certificateExpiry && (
								<CertificateExpiry
									expiresAt={certificateExpiry}
									automatic={Boolean(renewal)}
								/>
							)}
						</div>
					)}
					{status.detail && (
						<p className={`text-sm ${TONE_TEXT[status.tone]}`}>
							{status.detail}
						</p>
					)}
					{canManageDefinitions && (
						<div className="flex flex-wrap gap-2 border-t border-border/60 pt-3">
							{!integration.has_oauth_config ? (
								<Button
									size="sm"
									className="min-h-11 sm:min-h-8"
									onClick={onCreateOAuthConfig}
								>
									<Plus className="size-3" />
									Set Up OAuth
								</Button>
							) : (
								<>
									<OAuthPrimaryAction {...props} />
									{oauthConfig?.oauth_flow_type !==
										"workload_identity" &&
										isOAuthConnected &&
										props.canRefreshDefault &&
										!props.isBifrostClientIdentity &&
										oauthConfig?.expires_at && (
											<Button
												variant="outline"
												size="sm"
												className="min-h-11 sm:min-h-8"
												onClick={onOAuthRefresh}
												disabled={isRefreshPending}
												aria-label="Refresh default token"
											>
												{isRefreshPending ? (
													<Loader2 className="size-3 animate-spin motion-reduce:animate-none" />
												) : (
													<RotateCw className="size-3" />
												)}
												Refresh
											</Button>
										)}
									<Button
										variant="ghost"
										size="sm"
										className="min-h-11 sm:min-h-8"
										onClick={onEditOAuthConfig}
									>
										<Pencil className="size-3" />
										Edit
									</Button>
									<Button
										variant="ghost"
										size="sm"
										className="min-h-11 text-destructive sm:min-h-8"
										onClick={onDeleteOAuthConfig}
									>
										<Trash2 className="size-3" />
										Delete
									</Button>
								</>
							)}
						</div>
					)}
				</PopoverContent>
			</Popover>

			<Popover>
				<PopoverTrigger asChild>
					<Button
						variant="outline"
						size="sm"
						className="min-h-11 sm:min-h-8"
						aria-label="Defaults"
					>
						<span>
							{entityLabel}:{" "}
							<span className="font-mono text-xs">
								{integration.default_entity_id || "not set"}
							</span>
							{schema.length > 0 && (
								<span className="text-muted-foreground">
									{" "}
									· {setDefaults} of {schema.length} defaults
								</span>
							)}
						</span>
						<ChevronDown className="size-3 opacity-60" />
					</Button>
				</PopoverTrigger>
				<PopoverContent align="start" className="w-80 space-y-3">
					<div>
						<h2 className="text-sm font-medium">Defaults</h2>
						<p className="text-xs text-muted-foreground">
							Applied to new mappings.
						</p>
					</div>
					<dl
						aria-label="Configuration defaults"
						className="max-h-72 space-y-2 overflow-auto text-sm"
					>
						<div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
							<dt className="text-muted-foreground">
								Default {entityLabel}
							</dt>
							<dd className="max-w-full rounded-md bg-muted px-2 py-0.5 font-mono text-xs [overflow-wrap:anywhere]">
								{integration.default_entity_id || "\u2014"}
							</dd>
						</div>
						{schema.map((field) => (
							<div
								key={field.key}
								className="flex min-w-0 flex-wrap items-center justify-between gap-2"
							>
								<dt className="min-w-0 text-muted-foreground [overflow-wrap:anywhere]">
									{field.key}
									{field.required && (
										<span className="ml-1 text-destructive">
											*
										</span>
									)}
								</dt>
								<dd className="max-w-full rounded-md bg-muted px-2 py-0.5 font-mono text-xs [overflow-wrap:anywhere]">
									{formatDefaultValue(
										field,
										integration.config_defaults?.[
											field.key
										],
									)}
								</dd>
							</div>
						))}
					</dl>
					{canManageDefinitions && (
						<div className="border-t border-border/60 pt-3">
							<Button
								variant="outline"
								size="sm"
								className="min-h-11 sm:min-h-8"
								onClick={onOpenDefaultsDialog}
								aria-label="Configure default values"
							>
								<Pencil className="size-3" />
								Configure
							</Button>
						</div>
					)}
				</PopoverContent>
			</Popover>
		</>
	);
}

/** Shown only when the default connection is broken and needs action. */
export function IntegrationOAuthAlert(props: IntegrationOverviewProps) {
	if (props.integration.authentication_method === "config") return null;
	const status = oauthStatus(props);
	const renewal = props.oauthConfig?.certificate_renewal;
	if (renewal?.status === "failed") {
		return (
			<Alert variant="destructive">
				<AlertTriangle aria-hidden="true" />
				<AlertTitle>Certificate Renewal Failed</AlertTitle>
				<AlertDescription>
					<div className="flex flex-wrap items-center justify-between gap-3">
						<span>{renewal.error}</span>
						{props.canManageDefinitions && (
							<Button
								size="sm"
								variant="outline"
								onClick={props.onEditOAuthConfig}
							>
								Edit Connection
							</Button>
						)}
					</div>
				</AlertDescription>
			</Alert>
		);
	}
	if (status.tone !== "destructive") return null;
	return (
		<Alert variant="destructive">
			<AlertTitle>Default OAuth {status.label.toLowerCase()}</AlertTitle>
			<AlertDescription className="flex flex-wrap items-center justify-between gap-3">
				<span>
					Organizations without their own connection can't
					authenticate until it is fixed.
				</span>
				{props.canManageDefinitions && (
					<OAuthPrimaryAction {...props} />
				)}
			</AlertDescription>
		</Alert>
	);
}
