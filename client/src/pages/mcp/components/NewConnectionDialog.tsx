import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { $api } from "@/lib/api-client";
import type { components } from "@/lib/v1";
import { useOrganizations } from "@/hooks/useOrganizations";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
	TokenEndpointAuth,
	type TokenMethod,
} from "@/components/oauth/TokenEndpointAuth";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Checkbox } from "@/components/ui/checkbox";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogFooter,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import {
	AssertionSourceSelector,
	type AssertionSource,
} from "./AssertionSourceSelector";

/**
 * Configure a personal client or an organization connection.
 * The full edit page (with availability flags + tool catalog) opens
 * automatically after create.
 */
export function NewConnectionDialog({
	open,
	onOpenChange,
	serverId,
	serverUrl = "",
	workloadIdentityIncompatibility = null,
	workloadIdentityTokenEndpoint = null,
	workloadIdentityScope = null,
	isClientCredentials = false,
	bifrostClientId = null,
	allowPersonalConnections = false,
	isGlobalTemplate = false,
	hasPersonalCatalog = false,
}: {
	open: boolean;
	onOpenChange: (open: boolean) => void;
	serverId: string;
	serverUrl?: string;
	workloadIdentityIncompatibility?: string | null;
	workloadIdentityTokenEndpoint?: string | null;
	workloadIdentityScope?: string | null;
	isClientCredentials?: boolean;
	bifrostClientId?: string | null;
	allowPersonalConnections?: boolean;
	isGlobalTemplate?: boolean;
	hasPersonalCatalog?: boolean;
}) {
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const {
		data: organizations = [],
		isError: orgError,
		isLoading: orgLoading,
		isFetching: orgFetching,
		refetch: reloadOrganizations,
	} = useOrganizations({ enabled: open });

	const [createError, setCreateError] = useState<string | null>(null);
	const errorRef = useRef<HTMLParagraphElement>(null);
	const busy = useRef(false);
	useEffect(() => {
		if (createError) errorRef.current?.focus();
	}, [createError]);
	const [orgId, setOrgId] = useState<string>("");
	const [connectionScope, setConnectionScope] = useState<
		"organization" | "personal"
	>("organization");
	const [serverUrlOverride, setServerUrlOverride] = useState("");
	const [clientId, setClientId] = useState("");
	const [method, setMethod] = useState<TokenMethod>("client_secret_post");
	const [clientSecret, setClientSecret] = useState("");
	const [useBifrostClientId, setUseBifrostClientId] = useState(
		Boolean(bifrostClientId) && !isClientCredentials,
	);
	const [clientAuthentication, setClientAuthentication] = useState<
		"client_secret" | "workload_jwt"
	>("client_secret");
	const [assertionSource, setAssertionSource] =
		useState<AssertionSource | null>(null);
	const usingWorkloadJwt =
		isClientCredentials && clientAuthentication === "workload_jwt";
	const usingBifrostPublicClient =
		bifrostClientId !== null && useBifrostClientId && !usingWorkloadJwt;
	const registeredPublic = !isClientCredentials && method === "none";
	const canCreatePersonalCatalog =
		isGlobalTemplate &&
		allowPersonalConnections &&
		!isClientCredentials &&
		!bifrostClientId &&
		!hasPersonalCatalog;
	const isPersonalCatalog =
		canCreatePersonalCatalog && connectionScope === "personal";

	const create = $api.useMutation("post", "/api/mcp-connections");

	const handleCreate = async () => {
		if (busy.current || (!isPersonalCatalog && (orgLoading || orgError)))
			return;
		setCreateError(null);
		if (
			(!isPersonalCatalog && !orgId) ||
			(usingWorkloadJwt
				? !assertionSource
				: !usingBifrostPublicClient &&
					(!clientId || (!registeredPublic && !clientSecret)))
		) {
			setCreateError(
				usingWorkloadJwt
					? "Organization and identity source are required"
					: registeredPublic
						? isPersonalCatalog
							? "Client ID is required"
							: "Organization and client ID are required"
						: `${isPersonalCatalog ? "Client ID and client secret" : "Organization, client ID, and client secret"} are required`,
			);
			return;
		}
		busy.current = true;
		try {
			const body = {
				server_id: serverId,
				organization_id: isPersonalCatalog ? null : orgId,
				server_url_override: isPersonalCatalog
					? null
					: serverUrlOverride.trim() || null,
				client_id: usingWorkloadJwt
					? assertionSource!.client_id
					: usingBifrostPublicClient
						? bifrostClientId
						: clientId,
				...(usingWorkloadJwt
					? { assertion_source_id: assertionSource!.id }
					: usingBifrostPublicClient
						? {}
						: {
								...(!isClientCredentials && {
									token_endpoint_auth_method: method,
								}),
								...(!registeredPublic && {
									client_secret: clientSecret,
								}),
							}),
				available_in_chat: false,
				available_to_autonomous: false,
			} satisfies components["schemas"]["MCPConnectionCreateRequest"];
			const result = await create.mutateAsync({
				body,
			});
			toast.success(
				usingWorkloadJwt
					? "Connection verified and saved"
					: "Connection created",
			);
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/mcp-servers/{server_id}"],
			});
			onOpenChange(false);
			navigate(`/mcp-servers/${serverId}/connections/${result.id}/edit`);
		} catch (err) {
			setCreateError(
				err instanceof Error
					? err.message
					: "Failed to create connection",
			);
		} finally {
			busy.current = false;
		}
	};

	return (
		<Dialog
			open={open}
			onOpenChange={(next) => {
				if (!busy.current) onOpenChange(next);
			}}
		>
			<DialogContent
				className="flex max-h-[90dvh] flex-col overflow-hidden"
				onEscapeKeyDown={(event) => {
					if (busy.current) event.preventDefault();
				}}
				onPointerDownOutside={(event) => {
					if (busy.current) event.preventDefault();
				}}
			>
				<DialogHeader className="shrink-0">
					<DialogTitle>New MCP Connection</DialogTitle>
					<DialogDescription>
						{canCreatePersonalCatalog
							? "Choose whether people sign in directly or use an organization’s configuration."
							: "Link this server template to an organization and choose how it authenticates."}
					</DialogDescription>
				</DialogHeader>

				<div className="min-h-0 overflow-y-auto">
					<fieldset
						disabled={create.isPending}
						className="min-w-0 space-y-4"
					>
						{canCreatePersonalCatalog && (
							<fieldset className="space-y-2">
								<legend className="text-sm font-medium">
									Connection Scope
								</legend>
								<RadioGroup
									aria-label="Connection Scope"
									value={connectionScope}
									onValueChange={(scope) => {
										setConnectionScope(
											scope === "personal"
												? "personal"
												: "organization",
										);
										setCreateError(null);
									}}
								>
									<Label
										htmlFor="scope-organization"
										className="flex min-h-11 items-center gap-3 rounded-md border px-3"
									>
										<RadioGroupItem
											id="scope-organization"
											value="organization"
										/>
										Organization Connection
									</Label>
									<Label
										htmlFor="scope-personal"
										className="flex min-h-11 items-center gap-3 rounded-md border px-3"
									>
										<RadioGroupItem
											id="scope-personal"
											value="personal"
										/>
										Personal Connections
									</Label>
								</RadioGroup>
								{isPersonalCatalog && (
									<p className="text-xs text-muted-foreground">
										People can sign in without organization
										setup.
									</p>
								)}
							</fieldset>
						)}

						{!isPersonalCatalog && (
							<div className="space-y-2">
								<Label htmlFor="connection-org">
									Organization
								</Label>
								{orgError && (
									<div
										role="alert"
										className="space-y-2 text-sm text-destructive"
									>
										<p>Could not load organizations.</p>
										<Button
											type="button"
											variant="outline"
											className="min-h-11"
											disabled={orgFetching}
											onClick={() =>
												void reloadOrganizations()
											}
										>
											{orgFetching
												? "Retrying…"
												: "Retry organizations"}
										</Button>
									</div>
								)}
								{orgLoading && (
									<p
										role="status"
										className="text-sm text-muted-foreground"
									>
										Loading organizations…
									</p>
								)}
								{!orgLoading &&
									!orgError &&
									organizations.length === 0 && (
										<p className="text-sm text-muted-foreground">
											No organizations are available for
											this connection.
										</p>
									)}
								<Select
									value={orgId}
									onValueChange={(nextOrgId) => {
										setOrgId(nextOrgId);
										setAssertionSource(null);
										setCreateError(null);
									}}
									disabled={orgLoading || orgError}
								>
									<SelectTrigger
										id="connection-org"
										className="min-h-11 w-full"
									>
										<SelectValue placeholder="Select organization..." />
									</SelectTrigger>
									<SelectContent>
										{organizations.map((o) => (
											<SelectItem
												key={o.id}
												value={o.id}
												className="min-h-11 [overflow-wrap:anywhere]"
											>
												{o.name}
											</SelectItem>
										))}
									</SelectContent>
								</Select>
							</div>
						)}

						{!isPersonalCatalog && (
							<div className="space-y-2">
								<Label htmlFor="server_url_override">
									Server URL override
								</Label>
								<Input
									id="server_url_override"
									value={serverUrlOverride}
									onChange={(event) => {
										setServerUrlOverride(
											event.target.value,
										);
										setAssertionSource(null);
										setCreateError(null);
									}}
									placeholder={`Uses server template: ${serverUrl}`}
									className="min-h-11 font-mono text-xs"
								/>
								<p className="text-xs text-muted-foreground">
									{hasPersonalCatalog && allowPersonalConnections
										? "People use the template sign-in unless this organization connects to a different destination."
										: "Use this only when the organization connects to a different vendor deployment."}
								</p>
							</div>
						)}

						{isClientCredentials ? (
							<div className="space-y-2">
								<Label htmlFor="client_authentication">
									Client Authentication
								</Label>
								<Select
									value={clientAuthentication}
									onValueChange={(value) => {
										setClientAuthentication(
											value as
												| "client_secret"
												| "workload_jwt",
										);
										setCreateError(null);
									}}
								>
									<SelectTrigger
										id="client_authentication"
										className="min-h-11 w-full"
									>
										<SelectValue />
									</SelectTrigger>
									<SelectContent>
										<SelectItem value="client_secret">
											Client Secret
										</SelectItem>
										<SelectItem value="workload_jwt">
											Workload JWT
										</SelectItem>
									</SelectContent>
								</Select>
							</div>
						) : null}

						{usingWorkloadJwt ? (
							<AssertionSourceSelector
								mcpServerId={serverId}
								organizationId={
									isPersonalCatalog ? null : orgId || null
								}
								serverUrl={serverUrl}
								serverUrlOverride={
									serverUrlOverride.trim() || null
								}
								workloadIdentityIncompatibility={
									workloadIdentityIncompatibility
								}
								workloadIdentityTokenEndpoint={
									workloadIdentityTokenEndpoint
								}
								workloadIdentityScope={workloadIdentityScope}
								value={assertionSource?.id ?? null}
								onValueChange={setAssertionSource}
								disabled={create.isPending}
							/>
						) : (
							<>
								{Boolean(bifrostClientId) &&
									!isClientCredentials && (
										<div className="flex items-start gap-3 rounded-[var(--bf-radius-control)] border border-border/70 p-3">
											<Checkbox
												id="use-bifrost-client-id"
												checked={useBifrostClientId}
												onCheckedChange={(checked) =>
													setUseBifrostClientId(
														checked === true,
													)
												}
											/>
											<div className="space-y-1">
												<Label htmlFor="use-bifrost-client-id">
													Use Bifrost Client Identity
												</Label>
												<p className="text-xs text-muted-foreground">
													This server accepts
													URL-based OAuth client
													metadata. No client secret
													is required.
												</p>
											</div>
										</div>
									)}
								<div className="space-y-2">
									<Label htmlFor="client_id">Client ID</Label>
									<Input
										id="client_id"
										value={
											usingBifrostPublicClient
												? bifrostClientId
												: clientId
										}
										onChange={(e) =>
											setClientId(e.target.value)
										}
										readOnly={usingBifrostPublicClient}
										placeholder="abc123..."
										className="min-h-11 font-mono"
									/>
								</div>

								{!isClientCredentials &&
									!usingBifrostPublicClient && (
										<TokenEndpointAuth
											method={method}
											onChange={(value) => {
												setMethod(value);
												if (value === "none")
													setClientSecret("");
											}}
										/>
									)}
								{!usingBifrostPublicClient &&
									!registeredPublic && (
										<div className="space-y-2">
											<Label htmlFor="client_secret">
												Client Secret
											</Label>
											<Input
												id="client_secret"
												className="min-h-11"
												autoComplete="new-password"
												type="password"
												value={clientSecret}
												onChange={(e) =>
													setClientSecret(
														e.target.value,
													)
												}
												placeholder="••••••••••••••••"
											/>
										</div>
									)}
							</>
						)}
					</fieldset>
				</div>
				{createError && (
					<p
						ref={errorRef}
						tabIndex={-1}
						role="alert"
						className="shrink-0 outline-none text-sm text-destructive [overflow-wrap:anywhere]"
					>
						{createError}
					</p>
				)}
				<DialogFooter className="shrink-0">
					<Button
						type="button"
						className="min-h-11"
						variant="outline"
						onClick={() => {
							if (!busy.current) onOpenChange(false);
						}}
						disabled={create.isPending}
					>
						Cancel
					</Button>
					<Button
						type="button"
						className="min-h-11"
						onClick={handleCreate}
						disabled={
							create.isPending ||
							(!isPersonalCatalog &&
								(orgLoading ||
									orgError ||
									organizations.length === 0))
						}
					>
						{create.isPending
							? "Creating..."
							: createError
								? "Retry create"
								: usingWorkloadJwt
									? "Verify and Save"
									: "Create"}
					</Button>
				</DialogFooter>
			</DialogContent>
		</Dialog>
	);
}
