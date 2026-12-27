import { AlertTriangle, CheckCircle2, Circle } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import type { components } from "@/lib/v1";

type Requirement = components["schemas"]["SolutionConnectionRequirementPreview"];

const SOURCE_LABEL: Record<
	components["schemas"]["SolutionConnectionFieldPreview"]["source"],
	string
> = {
	override: "Organization override",
	mapping: "Organization mapping",
	personal: "Personal value",
	missing: "Missing",
};

export function SolutionConnectionRequirements({
	requirements,
}: {
	requirements: Requirement[];
}) {
	if (requirements.length === 0) return null;

	return (
		<section className="space-y-3" aria-labelledby="connection-requirements-heading">
			<div>
				<h3 id="connection-requirements-heading" className="text-sm font-medium">
					Connection Requirements
				</h3>
				<p className="mt-1 text-xs text-muted-foreground">
					Review destination templates and field sources. Credentials and personal access are never changed during import.
				</p>
			</div>
			<div className="space-y-3">
				{requirements.map((requirement) => {
					const isMcp = requirement.kind === "mcp_server";
					const fields = requirement.fields ?? [];
					const requestedScopes = requirement.requested_scopes ?? [];
					const issues = requirement.template_issues ?? [];
					const hasPersonalField = fields.some((field) => !field.managed);
					return (
						<div
							key={`${requirement.kind}:${requirement.name}`}
							className={
								"rounded-[var(--bf-radius-surface)] border p-4 " +
								(requirement.needs_admin_setup
									? "border-[var(--bf-warning)]/40 bg-[var(--bf-warning)]/5"
									: "")
							}
						>
							<div className="flex flex-wrap items-start justify-between gap-3">
								<div className="min-w-0">
									<p className="break-words text-sm font-medium">{requirement.name}</p>
									<div className="mt-1 flex flex-wrap gap-2">
										<Badge variant="outline" className="text-[10px]">
											{isMcp ? "MCP Server" : "Integration"}
										</Badge>
										{requirement.app_ids?.length ? (
											<span className="text-xs text-muted-foreground">
												{requirement.app_ids.length} affected {requirement.app_ids.length === 1 ? "App" : "Apps"}
											</span>
										) : null}
									</div>
								</div>
								<span
									className={
										"flex shrink-0 items-center gap-1 text-xs font-medium " +
										(requirement.needs_admin_setup
											? "text-[var(--bf-warning)]"
											: "text-[var(--bf-success)]")
									}
								>
									{requirement.needs_admin_setup ? (
										<AlertTriangle className="size-3.5" />
									) : (
										<CheckCircle2 className="size-3.5" />
									)}
									{requirement.needs_admin_setup
										? "Needs Admin Setup"
										: hasPersonalField
											? "Ready for Personal Connections"
											: "Admin Setup Complete"}
								</span>
							</div>

							{issues.length > 0 ? (
								<ul className="mt-3 space-y-1 text-xs text-[var(--bf-warning)]">
									{issues.map((issue) => <li key={issue}>{issue}</li>)}
								</ul>
							) : null}

							{requestedScopes.length > 0 ? (
								<div className="mt-3 border-t pt-3 text-xs">
									<p className="font-medium">Requested Permissions</p>
									<ul className="mt-1 flex flex-wrap gap-1.5" aria-label="Requested Permissions">
										{requestedScopes.map((scope) => (
											<li key={scope}>
												<Badge variant="outline" className="font-mono text-[10px]">{scope}</Badge>
											</li>
										))}
									</ul>
								</div>
							) : null}

							{fields.length > 0 ? (
								<dl className="mt-3 space-y-2 border-t pt-3 text-xs">
									{fields.map((field) => (
										<div key={field.key} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
											<dt className="min-w-0 font-medium">
												{field.label} <span className="font-mono text-muted-foreground">{field.key}</span>
											</dt>
											<dd className="flex items-center gap-1 text-muted-foreground">
												{field.source === "missing" ? <Circle className="size-3" /> : <CheckCircle2 className="size-3 text-[var(--bf-success)]" />}
												{field.managed
													? SOURCE_LABEL[field.source]
													: field.source === "missing"
														? "Each person supplies this when they connect"
														: SOURCE_LABEL[field.source]}
											</dd>
										</div>
									))}
								</dl>
							) : null}
						</div>
					);
				})}
			</div>
		</section>
	);
}
