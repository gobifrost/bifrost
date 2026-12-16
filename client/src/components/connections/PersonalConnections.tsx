import { useEffect, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Navigate, useLocation, useParams } from "react-router-dom";
import {
	ArrowRight,
	CheckCircle2,
	ChevronDown,
	CircleAlert,
	Loader2,
	Plug,
	RefreshCw,
	ServerCog,
} from "lucide-react";
import { SignInCard } from "@/components/auth/SignInCard";
import { Button } from "@/components/ui/button";
import {
	Tooltip,
	TooltipContent,
	TooltipTrigger,
} from "@/components/ui/tooltip";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import { LogoImage } from "@/components/EntityLogo";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogHeader,
	DialogTitle,
	DialogTrigger,
} from "@/components/ui/dialog";
import { $api, apiClient } from "@/lib/api-client";
import type { components } from "@/lib/v1";

type Kind = "integration" | "mcp_server";
type Schema = components["schemas"];
type Row =
	| (Schema["PersonalConnectionResponse"] & {
			kind: "integration";
			id: string;
	  })
	| (Schema["MCPPersonalConnection"] & { kind: "mcp_server"; id: string });
type MCPRow = Extract<Row, { kind: "mcp_server" }>;

function useConnections(organizationId?: string | null, only?: Kind) {
	const integrations = $api.useQuery(
		"get",
		"/api/integrations/personal-connections",
		{},
		{ enabled: only !== "mcp_server" },
	);
	const servers = $api.useQuery(
		"get",
		"/api/me/mcp-connections/available",
		{ params: { query: { organization_id: organizationId ?? undefined } } },
		{ enabled: only !== "integration" },
	);
	const rows: Row[] = [
		...(integrations.data ?? []).map((item) => ({
			...item,
			kind: "integration" as const,
			id: item.integration_id,
		})),
		...(servers.data ?? []).map((item) => ({
			...item,
			kind: "mcp_server" as const,
			id: item.connection_id,
		})),
	];
	const queries =
		only === "integration"
			? [integrations]
			: only === "mcp_server"
				? [servers]
				: [integrations, servers];
	return {
		rows,
		loading: queries.some((q) => q.isLoading),
		error: queries.some((q) => q.isError),
		refreshing: queries.some((q) => q.isFetching),
		refreshRow: async (row: Row) => {
			if (row.kind === "integration") {
				const { data } = await integrations.refetch({
					throwOnError: true,
				});
				return data?.find((item) => item.integration_id === row.id)
					?.status;
			}
			const { data } = await servers.refetch({ throwOnError: true });
			return data?.find((item) => item.connection_id === row.id)?.status;
		},
		refresh: async () => {
			await Promise.all(queries.map((q) => q.refetch()));
		},
	};
}

function redirectUri(id: string) {
	return window.location.origin + "/oauth/personal/" + id;
}

// Only pass known reasons and numeric support codes between windows. Provider
// descriptions may contain identifying details, links, or credentials.
const signInReasons = new Map([
	[
		"access_denied",
		"The provider denied access. Check consent and account permissions.",
	],
	[
		"consent_required",
		"The provider requires consent before you can connect.",
	],
	["login_required", "Sign in to the provider and try again."],
	[
		"interaction_required",
		"The provider needs another sign-in step. Try again.",
	],
	[
		"invalid_scope",
		"Ask an administrator to check the requested permissions.",
	],
	[
		"invalid_resource",
		"Ask an administrator to check the OAuth resource URL.",
	],
	[
		"invalid_client",
		"Ask an administrator to check the OAuth client identity.",
	],
	[
		"unauthorized_client",
		"The provider has not authorized this OAuth client.",
	],
	["invalid_request", "The provider rejected the sign-in request."],
	["provider", "The provider could not authorize this account."],
	["incomplete", "The provider did not return a complete sign-in response."],
	[
		"exchange",
		"Bifrost could not exchange the authorization code for access.",
	],
	["network", "Bifrost could not be reached to finish sign-in."],
]);

function supportCode(value: unknown) {
	return typeof value === "string"
		? value.match(/\bAADSTS[0-9]{4,10}\b/)?.[0]
		: undefined;
}

// A numeric support code can be more specific than the OAuth error.
const supportReasons = new Map([
	[
		"AADSTS165000",
		"Microsoft lost the sign-in session. Start again and finish in the same window.",
	],
	[
		"AADSTS650052",
		"Ask an administrator to check whether the requested service is enabled for your organization.",
	],
	[
		"AADSTS82007",
		"Microsoft rejected static consent. Ask an administrator to check the requested permissions.",
	],
]);

function signInError(reason: unknown, code: unknown) {
	const reference = supportCode(code);
	const detail =
		(reference && supportReasons.get(reference)) ??
		(typeof reason === "string" ? signInReasons.get(reason) : undefined);
	return `Sign-in failed. ${detail ?? "Try connecting again."}${reference ? " (" + reference + ")" : ""}`;
}

function ConnectionProgress({ children }: { children: ReactNode }) {
	return (
		<span
			role="status"
			className="inline-flex items-center gap-2 text-sm text-muted-foreground"
		>
			<Loader2
				aria-hidden
				className="size-4 animate-spin text-primary motion-reduce:animate-none"
			/>
			{children}
		</span>
	);
}

function connectionAnchor(kind: Kind, id: string) {
	return `connection-${kind}-${encodeURIComponent(id)}`;
}

function connectionIds(row: Row) {
	return row.kind === "mcp_server"
		? [row.id, ...(row.inherited_connection_ids ?? [])]
		: [row.id];
}

function matchesConnectionId(row: Row, id: string) {
	return connectionIds(row).includes(id);
}

function matchesConnectionAnchor(row: Row, anchor: string) {
	return connectionIds(row).some(
		(id) => connectionAnchor(row.kind, id) === anchor,
	);
}

function personalFields(row: Row) {
	return (row.fields ?? []).filter(
		(field) =>
			!field.managed &&
			(field.source === "missing" || field.source === "personal"),
	);
}

function PersonalRow({
	row,
	refreshRow,
	manage = false,
	targeted = false,
	anchor,
	accountSelector,
	onConfigure,
	onBack,
	onConnected,
}: {
	row: Row;
	refreshRow: (row: Row) => Promise<Row["status"] | undefined>;
	manage?: boolean;
	targeted?: boolean;
	anchor?: string;
	accountSelector?: ReactNode;
	onConfigure?: () => void;
	onBack?: () => void;
	onConnected?: () => void;
}) {
	const [editing, setEditing] = useState(false);
	const [fields, setFields] = useState<Record<string, string>>({});
	const [error, setError] = useState("");
	const [phase, setPhase] = useState<
		"signing-in" | "checking" | "disconnecting" | null
	>(null);
	const busy = phase !== null;
	const popup = useRef<Window | null>(null);
	const Placeholder = row.kind === "integration" ? Plug : ServerCog;
	const connected = row.status === "connected";
	const setup = row.status === "needs_setup";
	const reconnect = row.status === "needs_reconnect";
	const inputs = personalFields(row);
	const container = useRef<HTMLDivElement>(null);
	useEffect(() => {
		if (!targeted) return;
		container.current?.focus({ preventScroll: true });
		container.current?.scrollIntoView?.({ block: "nearest" });
	}, [targeted]);
	const context =
		row.kind === "mcp_server"
			? !accountSelector && row.organization_name
			: row.instance_key !== "default"
				? row.instance_key
				: null;
	const action = connected
		? "Disconnect"
		: reconnect
			? "Reconnect"
			: "Connect";
	useEffect(
		() => () => {
			popup.current?.close();
		},
		[row.id],
	);
	useEffect(() => {
		if (phase !== "signing-in" || !popup.current) return;
		function closePopup() {
			popup.current?.close();
			popup.current = null;
		}
		async function confirmConnection(reportedSuccess: boolean) {
			closePopup();
			setPhase("checking");
			try {
				const status = await refreshRow(row);
				if (status === "connected") {
					setFields({});
					setEditing(false);
					onConnected?.();
				} else if (reportedSuccess) {
					setError(
						"Sign-in finished, but the account is not connected. Try again.",
					);
				}
			} catch {
				setError(
					"Could not confirm the connection. Refresh to check its status.",
				);
			} finally {
				setPhase(null);
			}
		}
		function receive(event: MessageEvent) {
			if (
				!popup.current ||
				event.origin !== window.location.origin ||
				event.source !== popup.current ||
				event.data?.connection_id !== row.id
			)
				return;
			const prefix =
				row.kind === "integration" ? "personal_oauth_" : "mcp_oauth_";
			if (event.data.type === prefix + "success") {
				void confirmConnection(true);
			} else if (event.data.type === prefix + "error") {
				closePopup();
				setPhase(null);
				setError(
					signInError(event.data.reason, event.data.supportCode),
				);
			}
		}
		window.addEventListener("message", receive);
		const timer = window.setInterval(() => {
			if (popup.current?.closed) void confirmConnection(false);
		}, 500);
		return () => {
			window.removeEventListener("message", receive);
			window.clearInterval(timer);
		};
	}, [phase, refreshRow, onConnected, row]);

	async function change() {
		if (busy || popup.current) return;
		setError("");
		setPhase(connected ? "disconnecting" : "signing-in");
		try {
			if (connected) {
				const result =
					row.kind === "integration"
						? await apiClient.DELETE(
								"/api/integrations/{integration_id}/personal/oauth",
								{
									params: {
										path: { integration_id: row.id },
									},
								},
							)
						: await apiClient.DELETE(
								"/api/me/mcp-connections/{connection_id}",
								{ params: { path: { connection_id: row.id } } },
							);
				if (!result.response.ok) throw new Error();
				toast.success("Disconnected from Bifrost", {
					description:
						"To withdraw consent as well, review the app’s permissions with your provider.",
				});
				await refreshRow(row);
				setPhase(null);
				return;
			}
			// Open during the click so the browser does not block a delayed OAuth redirect.
			const win = window.open(
				"about:blank",
				"_blank",
				"width=600,height=720",
			);
			if (!win) {
				setError("Allow popups for this site and try again.");
				setPhase(null);
				return;
			}
			popup.current = win;
			const result =
				row.kind === "integration"
					? await apiClient.POST(
							"/api/integrations/{integration_id}/personal/oauth/authorize",
							{
								params: { path: { integration_id: row.id } },
								body: {
									fields,
									redirect_uri: redirectUri(row.id),
								},
							},
						)
					: await apiClient.POST(
							"/api/me/mcp-connections/{connection_id}/connect",
							{
								params: { path: { connection_id: row.id } },
								body: fields,
							},
						);
			if (!result.data?.authorization_url) throw new Error();
			if (popup.current !== win || win.closed) return;
			win.location.replace(result.data.authorization_url);
		} catch {
			popup.current?.close();
			popup.current = null;
			setError(
				connected
					? "Could not disconnect. Try again."
					: "Could not start sign-in. Check your connection settings and try again.",
			);
			setPhase(null);
		}
	}
	const needsFields = !connected && !setup && inputs.length > 0;
	const logo = (
		<LogoImage
			src={row.logo_url ?? null}
			size={40}
			aria-hidden
			className="shrink-0"
			imageClassName="object-contain p-1"
			fallback={<Placeholder className="size-5 text-muted-foreground" />}
		/>
	);
	const permissions = !setup && !!row.requested_scopes?.length && (
		<details className="group min-w-0 max-w-full text-xs text-muted-foreground">
			<summary className="flex cursor-pointer list-none items-center gap-1 hover:text-foreground [&::-webkit-details-marker]:hidden">
				Permissions ({row.requested_scopes.length})
				<ChevronDown
					aria-hidden
					className="size-3.5 shrink-0 group-open:rotate-180"
				/>
			</summary>
			<ul className="mt-2 flex flex-wrap gap-2">
				{row.requested_scopes.map((scope) => (
					<li
						key={scope}
						className="max-w-full rounded bg-muted px-2 py-1 font-mono [overflow-wrap:anywhere]"
					>
						{scope}
					</li>
				))}
			</ul>
		</details>
	);
	const feedback =
		phase === "checking" ? (
			<ConnectionProgress>Confirming connection…</ConnectionProgress>
		) : phase === "signing-in" ? (
			<ConnectionProgress>
				Complete sign-in in the other window.
			</ConnectionProgress>
		) : null;
	const failure = error && (
		<p role="alert" className="w-full text-sm text-destructive">
			{error}
		</p>
	);
	const open = needsFields && (editing || !!onBack);
	function closeDetails() {
		setFields({});
		setError("");
		setEditing(false);
		onBack?.();
	}

	const details = (
		<DialogContent
			showCloseButton={false}
			className="flex flex-col overflow-hidden"
		>
			<DialogHeader>
				<div className="flex items-center gap-3">
					{logo}
					<div className="min-w-0 space-y-1">
						<DialogTitle>
							{action} {row.connection_name}
						</DialogTitle>
						<DialogDescription>
							{row.kind === "mcp_server"
								? "MCP Server"
								: "Integration"}
							{context && <> · {context}</>}
						</DialogDescription>
					</div>
				</div>
			</DialogHeader>
			<form
				className="flex min-h-0 flex-col gap-5"
				onSubmit={(event) => {
					event.preventDefault();
					void change();
				}}
			>
				<div className="-mx-1 space-y-4 overflow-y-auto px-1 py-1">
					{inputs.map((field) => (
						<label
							key={field.key}
							className="grid min-w-0 gap-2 text-sm font-medium [overflow-wrap:anywhere]"
						>
							{field.label}
							<Input
								required
								maxLength={512}
								autoComplete="off"
								value={fields[field.key] ?? ""}
								disabled={busy}
								onChange={(event) =>
									setFields({
										...fields,
										[field.key]: event.target.value,
									})
								}
							/>
						</label>
					))}
					{permissions}
					{feedback}
					{failure}
				</div>
				<div className="flex items-center justify-end gap-2 border-t pt-4">
					<Button
						type="button"
						variant="ghost"
						disabled={busy}
						onClick={closeDetails}
					>
						{onBack ? "Back" : "Cancel"}
					</Button>
					<Button type="submit" disabled={busy}>
						{busy ? (
							<>
								<Loader2
									aria-hidden
									className="animate-spin motion-reduce:animate-none"
								/>
								Signing In…
							</>
						) : (
							<>
								Continue to Sign In <ArrowRight aria-hidden />
							</>
						)}
					</Button>
				</div>
			</form>
		</DialogContent>
	);

	const button = (
		<Button
			variant={connected ? "ghost" : "default"}
			size="sm"
			className="w-24"
			aria-label={
				phase === "disconnecting"
					? "Disconnecting…"
					: busy
						? "Signing In…"
						: undefined
			}
			disabled={busy}
			type="button"
			onClick={needsFields ? onConfigure : () => void change()}
		>
			{busy ? (
				<Loader2
					aria-hidden
					className="animate-spin motion-reduce:animate-none"
				/>
			) : (
				action
			)}
		</Button>
	);
	if (onBack)
		return (
			<Dialog
				open
				onOpenChange={(next) => {
					if (!next && !busy) closeDetails();
				}}
			>
				{details}
			</Dialog>
		);
	return (
		<div
			ref={container}
			id={
				manage
					? (anchor ?? connectionAnchor(row.kind, row.id))
					: undefined
			}
			tabIndex={targeted ? -1 : undefined}
			role="group"
			aria-label={row.connection_name}
			aria-current={targeted || undefined}
			className={
				onConfigure
					? "flex min-w-0 flex-wrap items-center gap-3 py-4"
					: "flex min-w-0 flex-wrap items-center gap-2 rounded-xl border bg-card p-3 sm:gap-3 sm:p-4 aria-current:border-primary aria-current:bg-primary/5 focus-visible:outline-none"
			}
		>
			{logo}
			<div className="min-w-0 flex-1">
				<div className="flex flex-wrap items-center gap-x-2 gap-y-1">
					<h3 className="min-w-0 text-sm font-semibold [overflow-wrap:anywhere]">
						{row.connection_name}
					</h3>
					<Badge variant="secondary">
						{row.kind === "integration" ? "Integration" : "MCP"}
					</Badge>
					{accountSelector}
				</div>
				<div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
					<div
						aria-live="polite"
						className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 empty:hidden"
					>
						{!open &&
							(feedback ??
								(setup ? (
									"An administrator needs to finish setup."
								) : connected ? (
									<Badge variant="success">
										<CheckCircle2 aria-hidden />
										Connected
									</Badge>
								) : reconnect ? (
									"Sign in again to restore access."
								) : (
									!onConfigure && (
										<Badge variant="outline">
											Not Connected
										</Badge>
									)
								)))}
						{context && (
							<span className="min-w-0 [overflow-wrap:anywhere]">
								{context}
							</span>
						)}
					</div>
					{permissions}
				</div>
			</div>
			{!setup &&
				(!connected || manage) &&
				(needsFields && !onConfigure ? (
					<Dialog
						open={open}
						onOpenChange={(next) => {
							if (next) setEditing(true);
							else if (!busy) closeDetails();
						}}
					>
						<DialogTrigger asChild>{button}</DialogTrigger>
						{details}
					</Dialog>
				) : (
					phase !== "checking" && button
				))}
			{!open && failure}
		</div>
	);
}

function McpTemplateCard({
	choices,
	target,
	refreshRow,
}: {
	choices: MCPRow[];
	target: string;
	refreshRow: (row: Row) => Promise<Row["status"] | undefined>;
}) {
	const initialChoice =
		choices.find((choice) => matchesConnectionAnchor(choice, target)) ??
		choices.find((choice) => choice.status === "connected") ??
		choices[0]!;
	const [selectedId, setSelectedId] = useState(initialChoice.id);
	const selected =
		choices.find((choice) => choice.id === selectedId) ?? initialChoice;
	const isTargetedChoice = matchesConnectionAnchor(selected, target);
	const accountName = (choice: MCPRow) =>
		choice.organization_name ?? "Personal";
	const hasChoices = choices.length > 1;
	return (
		<PersonalRow
			key={selected.id}
			row={selected}
			refreshRow={refreshRow}
			manage
			targeted={isTargetedChoice}
			anchor={isTargetedChoice ? target : undefined}
			accountSelector={
				hasChoices && (
					<Select value={selected.id} onValueChange={setSelectedId}>
						<SelectTrigger
							size="sm"
							aria-label={`Account for ${selected.connection_name}`}
							className="max-w-full"
						>
							<SelectValue />
						</SelectTrigger>
						<SelectContent>
							{choices.map((choice) => (
								<SelectItem key={choice.id} value={choice.id}>
									{accountName(choice)}
								</SelectItem>
							))}
						</SelectContent>
					</Select>
				)
			}
		/>
	);
}

export function MyConnections() {
	const { rows, loading, error, refreshing, refresh, refreshRow } =
		useConnections();
	const { hash } = useLocation();
	const target = hash.startsWith("#connection-") ? hash.slice(1) : "";
	const hasTarget = rows.some((row) => matchesConnectionAnchor(row, target));
	const integrations = rows.filter(
		(row): row is Extract<Row, { kind: "integration" }> =>
			row.kind === "integration",
	);
	const mcpTemplates = new Map<string, MCPRow[]>();
	for (const row of rows) {
		if (row.kind !== "mcp_server") continue;
		const choices = mcpTemplates.get(row.server_id) ?? [];
		choices.push(row);
		mcpTemplates.set(row.server_id, choices);
	}
	return (
		<section aria-label="Personal Connections" className="space-y-3">
			<header className="flex items-center justify-between gap-3">
				<p className="text-sm text-muted-foreground">
					Connect accounts for apps and Chat.
				</p>
				<Tooltip>
					<TooltipTrigger asChild>
						<Button
							variant="ghost"
							size="icon-sm"
							aria-label="Refresh"
							disabled={refreshing}
							onClick={() => void refresh()}
						>
							<RefreshCw
								aria-hidden
								className={
									refreshing
										? "animate-spin motion-reduce:animate-none"
										: undefined
								}
							/>
						</Button>
					</TooltipTrigger>
					<TooltipContent>Refresh connections</TooltipContent>
				</Tooltip>
			</header>
			{error && (
				<p role="alert">
					Some connections couldn’t load.{" "}
					<Button variant="link" onClick={() => void refresh()}>
						Retry Loading
					</Button>
				</p>
			)}
			{loading && (
				<ConnectionProgress>Loading connections…</ConnectionProgress>
			)}
			{target && !loading && !error && !hasTarget && (
				<p role="alert">
					The requested connection isn’t available for your account.
				</p>
			)}
			{!target && !loading && !error && !rows.length && (
				<p className="rounded-xl border border-dashed p-8 text-center text-sm text-muted-foreground">
					No personal connections are available for your account.
				</p>
			)}
			{integrations.map((row) => (
				<PersonalRow
					key={row.kind + row.id}
					row={row}
					refreshRow={refreshRow}
					manage
					targeted={matchesConnectionAnchor(row, target)}
				/>
			))}
			{[...mcpTemplates.entries()].map(([serverId, choices]) => (
				<McpTemplateCard
					key={serverId + target}
					choices={choices}
					target={target}
					refreshRow={refreshRow}
				/>
			))}
		</section>
	);
}

export function ConnectionPrompt({
	connectionId,
	kind,
	onConnected,
}: {
	connectionId: string;
	kind: Kind;
	onConnected?: () => void;
}) {
	const { rows, loading, refresh, refreshRow, error } = useConnections(
		undefined,
		kind,
	);
	const row = rows.find(
		(r) => r.kind === kind && matchesConnectionId(r, connectionId),
	);
	if (loading)
		return <ConnectionProgress>Checking connection…</ConnectionProgress>;
	if (error)
		return (
			<Button variant="outline" onClick={() => void refresh()}>
				Retry Loading Connection
			</Button>
		);
	if (!row)
		return (
			<p role="alert">
				This connection isn’t available for your account.
			</p>
		);
	return (
		<PersonalRow
			row={row}
			refreshRow={refreshRow}
			onConnected={onConnected}
		/>
	);
}

type Requirement = { name: string; kind: Kind; needs_admin_setup: boolean };
interface ConnectionGateProps {
	requirements: Requirement[];
	organizationId: string | null;
	refreshRequirements: () => Promise<unknown>;
	children: ReactNode;
}

export function ConnectionGate(props: ConnectionGateProps) {
	if (!props.requirements.length) return props.children;
	return <RequiredConnections {...props} />;
}

function RequiredConnections({
	requirements,
	organizationId,
	refreshRequirements,
	children,
}: ConnectionGateProps) {
	const [configuring, setConfiguring] = useState<string>();
	const only = requirements.every((r) => r.kind === requirements[0].kind)
		? requirements[0].kind
		: undefined;
	const { rows, loading, refresh, refreshRow, error } = useConnections(
		organizationId,
		only,
	);
	if (loading)
		return (
			<ConnectionProgress>
				Checking required connections…
			</ConnectionProgress>
		);
	const missing = requirements
		.map((req) => {
			const matches = rows.filter(
				(r) =>
					r.kind === req.kind &&
					r.connection_name === req.name &&
					(r.kind !== "integration" || r.instance_key === "default"),
			);
			const candidates =
				organizationId === null && req.kind === "mcp_server"
					? matches.filter(
							(match) =>
								match.kind === "mcp_server" &&
								match.organization_id === null,
						)
					: matches;
			return {
				req,
				row:
					!req.needs_admin_setup && candidates.length === 1
						? candidates[0]
						: undefined,
			};
		})
		.filter(({ row }) => row?.status !== "connected");
	if (!missing.length && !error) return children;
	const active = missing.find(
		({ row }) => row && row.kind + row.id === configuring,
	)?.row;
	if (
		active &&
		active.status !== "needs_setup" &&
		personalFields(active).length > 0
	) {
		return (
			<PersonalRow
				key={configuring}
				row={active}
				refreshRow={refreshRow}
				onBack={() => setConfiguring(undefined)}
				onConnected={() => setConfiguring(undefined)}
			/>
		);
	}
	return (
		<Dialog open>
			<DialogContent
				showCloseButton={false}
				className="flex flex-col gap-4 overflow-hidden sm:max-w-lg"
			>
				<DialogHeader>
					<DialogTitle>Connect Your Accounts</DialogTitle>
					<DialogDescription>
						Sign in to the services this app needs before it opens.
					</DialogDescription>
				</DialogHeader>
				{error && <p role="alert">Some connections couldn’t load.</p>}
				<div className="min-h-0 divide-y overflow-y-auto border-y">
					{missing.map(({ req, row }) =>
						row ? (
							<PersonalRow
								key={row.kind + row.id}
								row={row}
								refreshRow={refreshRow}
								onConfigure={() =>
									setConfiguring(row.kind + row.id)
								}
							/>
						) : (
							<div
								key={req.kind + req.name}
								className="flex items-center gap-3 py-4"
							>
								<LogoImage
									size={40}
									src={null}
									aria-hidden
									className="shrink-0"
									fallback={
										<CircleAlert className="size-5 text-warning" />
									}
								/>
								<div className="min-w-0">
									<div className="flex flex-wrap items-center gap-2">
										<h3 className="text-sm font-semibold [overflow-wrap:anywhere]">
											{req.name}
										</h3>
										<Badge variant="secondary">
											{req.kind === "integration"
												? "Integration"
												: "MCP"}
										</Badge>
									</div>
									<p className="mt-1 text-xs text-muted-foreground">
										An administrator needs to finish setup.
									</p>
								</div>
							</div>
						),
					)}
				</div>
				<div className="flex items-center justify-between gap-2">
					<Button variant="ghost" size="sm" asChild>
						<a href="/apps">Back to Apps</a>
					</Button>
					<Button
						size="sm"
						variant="outline"
						onClick={() =>
							void Promise.all([refreshRequirements(), refresh()])
						}
					>
						<RefreshCw aria-hidden />
						Check Again
					</Button>
				</div>
			</DialogContent>
		</Dialog>
	);
}

// External reauthentication links have no in-app opener. Inline prompts keep
// Chat, Apps and Settings mounted and receive the popup result in place.
export function ConnectionLink({ kind }: { kind: Kind }) {
	const { connectionId } = useParams();
	return (
		<Navigate
			replace
			to={`/user-settings/connections#${connectionAnchor(kind, connectionId!)}`}
		/>
	);
}

export function PersonalCallback() {
	const { integrationId } = useParams();
	const started = useRef(false);
	const [result, setResult] = useState<{ error?: string } | null>(null);
	useEffect(() => {
		if (!integrationId || started.current) return;
		started.current = true;
		const params = new URLSearchParams(window.location.search);
		const code = params.get("code");
		const state = params.get("state");
		window.history.replaceState(null, "", window.location.pathname);
		function complete(reason?: string, description?: string | null) {
			const reference = supportCode(description);
			setResult({
				error: reason ? signInError(reason, reference) : undefined,
			});
			if (window.opener) {
				window.opener.postMessage(
					{
						type: reason
							? "personal_oauth_error"
							: "personal_oauth_success",
						connection_id: integrationId,
						reason,
						supportCode: reference,
					},
					window.location.origin,
				);
				window.close();
			}
		}
		const error = params.get("error");
		if (error !== null) {
			complete(
				signInReasons.has(error) ? error : "provider",
				params.get("error_description"),
			);
			return;
		}
		if (!code || !state) {
			complete("incomplete");
			return;
		}
		void apiClient
			.POST(
				"/api/integrations/{integration_id}/personal/oauth/callback",
				{
					params: { path: { integration_id: integrationId } },
					body: {
						code,
						state,
						redirect_uri: redirectUri(integrationId),
					},
				},
			)
			.then(({ response, data }) => {
				if (response.ok && data?.success === true) complete();
				else complete("exchange", data?.error_message);
			})
			.catch(() => complete("network"));
	}, [integrationId]);
	return (
		<main>
			<SignInCard
				description={
					<span
						role="status"
						aria-busy={!result}
						className="inline-flex items-center gap-2"
					>
						{!result ? (
							<>
								<Loader2
									aria-hidden
									className="size-5 animate-spin text-primary motion-reduce:animate-none"
								/>
								Finishing sign-in…
							</>
						) : result.error ? (
							<>
								<CircleAlert
									aria-hidden
									className="size-5 shrink-0 text-destructive"
								/>
								{result.error}
							</>
						) : (
							<>
								<CheckCircle2
									aria-hidden
									className="size-5 text-success"
								/>
								Account connected
							</>
						)}
					</span>
				}
			>
				<p className="text-center text-sm text-muted-foreground">
					{result
						? "You can close this window."
						: window.opener
							? "This window will close automatically."
							: "Please keep this window open."}
				</p>
			</SignInCard>
		</main>
	);
}
