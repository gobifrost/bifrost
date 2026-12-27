import { Link } from "react-router-dom";
import { Building2, ChevronRight, UserRound } from "lucide-react";
import { cn } from "@/lib/utils";
import type { components } from "@/lib/v1";

type ConnectionSummary = Pick<
	components["schemas"]["MCPConnectionPublic"],
	| "id"
	| "organization_id"
	| "service_oauth_token_id"
	| "use_personal_connections"
	| "available_in_chat"
	| "available_to_autonomous"
	| "tools"
>;

export function ServerConnectionList({
	serverId,
	allowPersonalConnections,
	connections,
	organizationNames,
}: {
	serverId: string;
	allowPersonalConnections: boolean;
	connections: ConnectionSummary[];
	organizationNames: Map<string, string>;
}) {
	return (
		<ul
			aria-label="Server connections"
			className="grid min-w-0 gap-4 @min-[44rem]:grid-cols-2 @min-[68rem]:grid-cols-3"
		>
			{connections.map((connection) => {
				const organizationId = connection.organization_id;
				const personalCatalog = organizationId === null;
				const personalChat =
					allowPersonalConnections &&
					connection.use_personal_connections;
				const individualSignIn =
					personalCatalog ||
					(personalChat && !connection.service_oauth_token_id);
				const name = personalCatalog
					? "Personal Connections"
					: (organizationNames.get(organizationId) ?? organizationId);
				const Icon = personalCatalog ? UserRound : Building2;
				const tools = connection.tools ?? [];
				const enabled = tools.filter((tool) => tool.enabled).length;
				return (
					<li key={connection.id} className="min-w-0">
						<Link
							aria-label={
								personalCatalog
									? `View ${name}`
									: `Manage ${name} connection`
							}
							to={`/mcp-servers/${serverId}/connections/${connection.id}/edit`}
							className="group block h-full overflow-hidden rounded-xl border bg-card shadow-sm transition hover:border-primary/50 hover:shadow-md focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring motion-reduce:transition-none"
						>
							<div className="flex items-center gap-3 border-b border-border/70 bg-muted/85 px-4 py-3.5">
								<span
									className={cn(
										"grid size-10 shrink-0 place-items-center rounded-xl border border-border/80 shadow-xs",
										personalCatalog
											? "bg-primary/10 text-primary"
											: "bg-card text-foreground",
									)}
								>
									<Icon aria-hidden className="size-5" />
								</span>
								<div className="min-w-0 flex-1">
									<h3 className="text-base font-semibold leading-snug [overflow-wrap:anywhere]">
										{name}
									</h3>
									<p className="mt-0.5 text-xs text-muted-foreground">
										{individualSignIn
											? "Individual Sign-In"
											: connection.service_oauth_token_id
												? "Service Account Connected"
												: "No Service Connection"}
									</p>
								</div>
								<ChevronRight
									aria-hidden
									className="size-4 shrink-0 text-muted-foreground group-hover:text-primary"
								/>
							</div>
							<dl className="space-y-2.5 px-4 py-3.5 text-sm [&>div]:flex [&>div]:justify-between [&>div]:gap-3 [&_dt]:text-muted-foreground [&_dd]:text-right [&_dd]:font-medium">
								<div>
									<dt>Tools</dt>
									<dd className="tabular-nums">
										{tools.length
											? `${enabled} of ${tools.length} enabled`
											: "None Cached"}
									</dd>
								</div>
								<div>
									<dt>User Chat</dt>
									<dd>
										{personalChat
											? "Personal Account"
											: connection.available_in_chat
												? "Available"
												: "Unavailable"}
									</dd>
								</div>
								<div>
									<dt>Autonomous Agents</dt>
									<dd>
										{!personalCatalog &&
										connection.available_to_autonomous
											? "Available"
											: "Unavailable"}
									</dd>
								</div>
							</dl>
						</Link>
					</li>
				);
			})}
		</ul>
	);
}
