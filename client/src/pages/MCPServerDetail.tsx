import { NewConnectionDialog } from "./mcp/components/NewConnectionDialog";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { ServerSettingsSummary } from "./mcp/components/ServerSettingsSummary";
import { ServerConnectionList } from "./mcp/components/ServerConnectionList";
import {
	PageScrollArea,
	PageWorkspace,
} from "@/components/layout/PageWorkspace";
/**
 * MCPServerDetail — server detail with Connections / Server settings / Manifest
 * tabs (mockup §4).
 *
 * Connections tab is the default — that's where 99% of admin work happens.
 * Server settings summarize the template; Manifest explains sync support.
 */

import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Plus, RefreshCw, Server, Trash2 } from "lucide-react";

import {
	AlertDialog,
	AlertDialogAction,
	AlertDialogCancel,
	AlertDialogContent,
	AlertDialogDescription,
	AlertDialogFooter,
	AlertDialogHeader,
	AlertDialogTitle,
} from "@/components/ui/alert-dialog";

import { LogoImage } from "@/components/EntityLogo";
import {
	Tooltip,
	TooltipContent,
	TooltipTrigger,
} from "@/components/ui/tooltip";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";

import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsTrigger } from "@/components/ui/tabs";
import { TabsToolbar } from "@/components/ui/tabs-toolbar";
import { $api } from "@/lib/api-client";
import { useOrganizations } from "@/hooks/useOrganizations";
import { toast } from "sonner";

export function MCPServerDetail() {
	const { id } = useParams<{ id: string }>();
	const navigate = useNavigate();
	const queryClient = useQueryClient();

	const {
		data: server,
		isLoading,
		error,
		isFetching,
		refetch,
	} = $api.useQuery(
		"get",
		"/api/mcp-servers/{server_id}",
		{ params: { path: { server_id: id! } } },
		{ enabled: !!id },
	);

	const { data: organizations = [] } = useOrganizations();
	const orgById = useMemo(() => {
		const map = new Map<string, string>();
		for (const o of organizations) map.set(o.id, o.name);
		return map;
	}, [organizations]);

	const [view, setView] = useState("connections");
	const [createOpen, setCreateOpen] = useState(false);
	const [deleteOpen, setDeleteOpen] = useState(false);

	const deleteServer = $api.useMutation(
		"delete",
		"/api/mcp-servers/{server_id}",
	);

	const handleDelete = async () => {
		if (!id || deleteServer.isPending) return;
		try {
			await deleteServer.mutateAsync({
				params: { path: { server_id: id }, query: { hard: true } },
			});
			setDeleteOpen(false);
			toast.success("MCP server deleted");
			queryClient.invalidateQueries({
				queryKey: ["get", "/api/mcp-servers"],
			});
			navigate("/mcp-servers");
		} catch (err) {
			toast.error(
				err instanceof Error ? err.message : "Failed to delete server",
			);
		}
	};

	if (isLoading) {
		return (
			<div
				role="status"
				aria-label="Loading MCP server"
				className="space-y-4 max-w-7xl mx-auto"
			>
				<Skeleton className="h-10 w-1/3" />
				<Skeleton className="h-32 w-full" />
			</div>
		);
	}

	if (error && !server)
		return (
			<Alert variant="destructive" className="mx-auto max-w-3xl">
				<AlertDescription>
					Server details could not be loaded. Retry to check access
					and availability.
				</AlertDescription>
				<Button
					type="button"
					variant="outline"
					className="min-h-11 mt-3 w-fit"
					disabled={isFetching}
					onClick={() => {
						void refetch();
					}}
				>
					{isFetching ? "Retrying…" : "Retry server"}
				</Button>
			</Alert>
		);

	if (!server) {
		return (
			<Card className="max-w-3xl mx-auto">
				<CardContent className="py-12 text-center">
					<p className="text-muted-foreground">
						MCP server not found.
					</p>
					<Button
						variant="outline"
						className="mt-4"
						onClick={() => navigate("/mcp-servers")}
					>
						<ArrowLeft className="h-4 w-4 mr-1" />
						Back to MCP Servers
					</Button>
				</CardContent>
			</Card>
		);
	}

	return (
		<PageWorkspace className="@container mx-auto w-full max-w-7xl gap-4">
			{error && (
				<Alert variant="destructive">
					<AlertDescription>
						Server details could not refresh. Showing the last
						available snapshot.
					</AlertDescription>
					<Button
						type="button"
						variant="outline"
						className="min-h-11 mt-3 w-fit"
						disabled={isFetching}
						onClick={() => {
							void refetch();
						}}
					>
						{isFetching ? "Retrying…" : "Retry server"}
					</Button>
				</Alert>
			)}
			<header className="space-y-3">
				<div className="flex items-center justify-between">
					<Link
						to="/mcp-servers"
						className="inline-flex min-h-8 items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground focus-visible:outline-ring [@media(pointer:coarse)]:min-h-11"
					>
						<ArrowLeft className="size-3.5" />
						MCP Servers
					</Link>
					<Tooltip>
						<TooltipTrigger asChild>
							<Button
								variant="ghost"
								size="icon-sm"
								aria-label="Delete Server"
								className="size-8 [@media(pointer:coarse)]:size-11"
								onClick={() => {
									deleteServer.reset();
									setDeleteOpen(true);
								}}
							>
								<Trash2 />
							</Button>
						</TooltipTrigger>
						<TooltipContent>Delete Server</TooltipContent>
					</Tooltip>
				</div>
				<div className="flex items-start gap-3 sm:items-center">
					<LogoImage
						src={server.logo_url ?? null}
						size={48}
						aria-hidden
						className="shrink-0"
						imageClassName="object-contain p-1.5"
						fallback={
							<Server className="size-6 text-muted-foreground" />
						}
					/>
					<div className="min-w-0">
						<div className="flex flex-wrap items-center gap-x-3 gap-y-1">
							<h1 className="font-display text-2xl font-semibold tracking-tight [overflow-wrap:anywhere]">
								{server.name}
							</h1>
							<Badge
								variant={
									server.is_active ? "success" : "secondary"
								}
							>
								{server.is_active ? "Active" : "Inactive"}
							</Badge>
						</div>
						<code className="block break-all text-xs leading-5 text-muted-foreground">
							{server.server_url}
						</code>
					</div>
				</div>
			</header>

			<Tabs
				value={view}
				onValueChange={setView}
				className="flex min-h-0 w-full flex-1 flex-col"
			>
				<TabsToolbar
					aria-label="Server views"
					actions={
						view === "connections" && (
							<>
								<Tooltip>
									<TooltipTrigger asChild>
										<Button
											variant="ghost"
											size="icon-sm"
											aria-label="Refresh Connections"
											className="size-8 [@media(pointer:coarse)]:size-11"
											disabled={isFetching}
											onClick={() => void refetch()}
										>
											<RefreshCw
												className={
													isFetching
														? "motion-safe:animate-spin"
														: undefined
												}
											/>
										</Button>
									</TooltipTrigger>
									<TooltipContent>
										Refresh Connections
									</TooltipContent>
								</Tooltip>
								<Button
									size="sm"
									className="[@media(pointer:coarse)]:min-h-11"
									onClick={() => setCreateOpen(true)}
								>
									<Plus />
									New Connection
								</Button>
							</>
						)
					}
				>
					<TabsTrigger value="connections">Connections</TabsTrigger>
					<TabsTrigger value="settings">Server Settings</TabsTrigger>
					<TabsTrigger value="manifest">Manifest</TabsTrigger>
				</TabsToolbar>

				<TabsContent
					value="connections"
					className="flex min-h-0 flex-1 flex-col pt-2"
				>
					<PageScrollArea className="-mx-2 px-2 pb-4 pt-0.5">
						{server.connections && server.connections.length > 0 ? (
							<ServerConnectionList
								allowPersonalConnections={
									server.allow_personal_connections ===
										true &&
									server.oauth_flow_type ===
										"authorization_code"
								}
								serverId={server.id}
								connections={server.connections}
								organizationNames={orgById}
							/>
						) : (
							<Card>
								<CardContent className="py-8 text-center">
									<p className="font-medium text-foreground">
										No connections yet.
									</p>
									<p className="mx-auto mt-1 max-w-md text-muted-foreground">
										Choose New Connection to set up access
										for an organization or a shared account.
									</p>
								</CardContent>
							</Card>
						)}
					</PageScrollArea>
				</TabsContent>

				<TabsContent
					value="settings"
					className="flex min-h-0 flex-1 flex-col pt-2"
				>
					<PageScrollArea>
						<ServerSettingsSummary server={server} />
					</PageScrollArea>
				</TabsContent>

				<TabsContent
					value="manifest"
					className="flex min-h-0 flex-1 flex-col pt-2"
				>
					<PageScrollArea>
						<Card>
							<CardContent className="py-6">
								<p className="text-sm text-muted-foreground">
									Manifest export/import for this server
									template is round-tripped through{" "}
									<code className="text-xs">
										.bifrost/mcp-servers.yaml
									</code>{" "}
									during a global manifest sync. Per-server
									export here is a future enhancement.
								</p>
							</CardContent>
						</Card>
					</PageScrollArea>
				</TabsContent>
			</Tabs>

			<NewConnectionDialog
				open={createOpen}
				onOpenChange={setCreateOpen}
				serverId={server.id}
				serverUrl={server.server_url}
				workloadIdentityIncompatibility={
					server.workload_identity_incompatibility
				}
				workloadIdentityTokenEndpoint={
					server.workload_identity_token_endpoint
				}
				workloadIdentityScope={server.workload_identity_scope}
				isClientCredentials={
					server.oauth_flow_type === "client_credentials"
				}
				bifrostClientId={server.public_client_id}
				allowPersonalConnections={server.allow_personal_connections}
				isGlobalTemplate={server.organization_id === null}
				hasPersonalCatalog={server.connections?.some(
					(connection) => connection.organization_id === null,
				)}
			/>

			<AlertDialog
				open={deleteOpen}
				onOpenChange={(open) => {
					if (!deleteServer.isPending) setDeleteOpen(open);
				}}
			>
				<AlertDialogContent className="flex max-h-[90dvh] flex-col overflow-hidden">
					<AlertDialogHeader className="min-h-0 overflow-y-auto">
						<AlertDialogTitle>
							Delete this MCP server?
						</AlertDialogTitle>
						<AlertDialogDescription className="[overflow-wrap:anywhere]">
							This will permanently remove the server template{" "}
							<strong>{server.name}</strong> and cascade-delete
							all connections, cached tool catalogs, and per-user
							credentials linked to it. Agents using these tools
							will lose access immediately. This cannot be undone.
						</AlertDialogDescription>
					</AlertDialogHeader>
					{deleteServer.isError && (
						<p role="alert" className="text-sm text-destructive">
							The server could not be deleted. Try again.
						</p>
					)}
					<AlertDialogFooter className="shrink-0">
						<AlertDialogCancel
							className="min-h-11 lg:min-h-11"
							disabled={deleteServer.isPending}
						>
							Cancel
						</AlertDialogCancel>
						<AlertDialogAction
							onClick={(event) => {
								event.preventDefault();
								void handleDelete();
							}}
							disabled={deleteServer.isPending}
							variant="destructive"
							className="min-h-11 lg:min-h-11"
						>
							{deleteServer.isPending
								? "Deleting..."
								: deleteServer.isError
									? "Retry deletion"
									: "Delete server"}
						</AlertDialogAction>
					</AlertDialogFooter>
				</AlertDialogContent>
			</AlertDialog>
		</PageWorkspace>
	);
}
