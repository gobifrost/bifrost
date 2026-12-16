import { useState } from "react";
import { ServerCog } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { LogoDropZone } from "@/components/LogoDropZone";
import { ConnectionFieldEditor } from "@/components/connections/ConnectionFieldEditor";
import { $api } from "@/lib/api-client";
import type { components } from "@/lib/v1";

type MCPServer = components["schemas"]["MCPServerPublic"];
type ConnectionField = components["schemas"]["ConnectionField"];

export function ServerSettingsSummary({ server }: { server: MCPServer }) {
	const queryClient = useQueryClient();
	const updateServer = $api.useMutation(
		"patch",
		"/api/mcp-servers/{server_id}",
	);
	const { data: integrations } = $api.useQuery("get", "/api/integrations");
	const [connectionFields, setConnectionFields] = useState<ConnectionField[]>(
		server.connection_fields ?? [],
	);
	const [allowPersonalConnections, setAllowPersonalConnections] = useState(
		server.allow_personal_connections,
	);

	const invalidateServer = () => {
		void queryClient.invalidateQueries({
			queryKey: [
				"get",
				"/api/mcp-servers/{server_id}",
				{ params: { path: { server_id: server.id } } },
			],
		});
		void queryClient.invalidateQueries({
			queryKey: ["get", "/api/mcp-servers"],
		});
	};

	const saveConnectionSettings = async () => {
		try {
			await updateServer.mutateAsync({
				params: { path: { server_id: server.id } },
				body: {
					connection_fields: connectionFields,
					allow_personal_connections: allowPersonalConnections,
				},
			});
			invalidateServer();
			toast.success("MCP server settings saved");
		} catch (error) {
			toast.error(
				error instanceof Error
					? error.message
					: "Unable to save MCP server settings",
			);
		}
	};

	return (
		<div className="space-y-4">
			<Card>
				<CardContent className="space-y-6 p-[var(--bf-surface-pad)]">
					<div className="flex items-center gap-4">
						<LogoDropZone
							uploadUrl={`/api/mcp-servers/${server.id}/logo`}
							deleteUrl={`/api/mcp-servers/${server.id}/logo`}
							previewUrl={
								server.logo_url ??
								`/api/mcp-servers/${server.id}/logo`
							}
							fallback={<ServerCog className="size-8" />}
							size={80}
							ariaLabel="Upload MCP server logo"
							onChange={invalidateServer}
						/>
						<div>
							<p className="text-sm font-medium">Server Logo</p>
							<p className="text-sm text-muted-foreground">
								Refreshing tools imports icons embedded by the
								server or hosted on its own domain. Upload a PNG,
								JPEG, or SVG to use your own logo instead.
							</p>
						</div>
					</div>
					<dl className="grid min-w-0 gap-5 sm:grid-cols-2">
						{[
							{ label: "Name", value: server.name, mono: false },
							{
								label: "Server URL",
								value: server.server_url,
								mono: true,
							},
							{
								label: "Redirect URL",
								value: server.redirect_url ?? "Not set",
								mono: !!server.redirect_url,
							},
							{
								label: "OAuth Provider",
								value:
									server.oauth_provider_id ??
									"Not configured",
								mono: !!server.oauth_provider_id,
							},
						].map((field) => (
							<div
								key={field.label}
								className="min-w-0 space-y-1"
							>
								<dt className="text-xs text-muted-foreground">
									{field.label}
								</dt>
								<dd
									className={`[overflow-wrap:anywhere] ${field.mono ? "font-mono text-xs" : "text-sm"}`}
								>
									{field.value}
								</dd>
							</div>
						))}
					</dl>
					{server.discovery_metadata && (
						<details
							aria-labelledby="server-discovery-heading"
							className="min-w-0 space-y-3"
						>
							<summary
								id="server-discovery-heading"
								className="cursor-pointer text-sm font-semibold"
							>
								Discovery Metadata
							</summary>
							<pre
								tabIndex={0}
								aria-label="Discovery metadata JSON"
								className="max-h-80 overflow-y-auto whitespace-pre-wrap rounded-[var(--bf-radius-surface)] border bg-muted/40 p-4 font-mono text-xs [overflow-wrap:anywhere] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
							>
								{JSON.stringify(
									server.discovery_metadata,
									null,
									2,
								)}
							</pre>
						</details>
					)}
				</CardContent>
			</Card>

			<Card>
				<CardContent className="space-y-5 p-[var(--bf-surface-pad)]">
					<div className="flex items-center justify-between gap-4 rounded-[var(--bf-radius-surface)] border border-border/70 p-4">
						<div className="space-y-1">
							<Label htmlFor="allow-personal-connections">
								Allow Personal Connections
							</Label>
							<p className="text-sm text-muted-foreground">
								Let eligible users connect their own account to
								this server.
							</p>
						</div>
						<Switch
							id="allow-personal-connections"
							checked={allowPersonalConnections}
							onCheckedChange={setAllowPersonalConnections}
							disabled={updateServer.isPending}
						/>
					</div>
					<ConnectionFieldEditor
						fields={connectionFields}
						onChange={setConnectionFields}
						sourceIntegrations={(integrations?.items ?? []).map(
							(integration) => integration.name,
						)}
						disabled={updateServer.isPending}
					/>
					<div className="flex justify-end">
						<Button
							type="button"
							disabled={updateServer.isPending}
							onClick={() => void saveConnectionSettings()}
						>
							{updateServer.isPending
								? "Saving…"
								: "Save Connection Settings"}
						</Button>
					</div>
				</CardContent>
			</Card>
		</div>
	);
}
