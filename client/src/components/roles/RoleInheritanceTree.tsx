import { useState } from "react";
import { ChevronRight, ShieldCheck } from "lucide-react";
import { Link } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useRoleInclusions } from "@/hooks/useRoles";
import type { components } from "@/lib/v1";

type RoleSummary = components["schemas"]["RoleSummary"];

function InheritedRole({
	role,
	via,
	depth,
}: {
	role: RoleSummary;
	via: string;
	depth: number;
}) {
	const [expanded, setExpanded] = useState(false);
	return (
		<li>
			<div
				className="flex min-h-8 items-center gap-2 text-sm"
				style={{ paddingLeft: depth * 20 }}
			>
				<Button
					type="button"
					variant="ghost"
					size="icon-sm"
					className="size-6 shrink-0 max-sm:size-11"
					aria-expanded={expanded}
					aria-label={`${expanded ? "Collapse" : "Expand"} ${role.name}`}
					onClick={() => setExpanded((open) => !open)}
				>
					<ChevronRight
						className={expanded ? "rotate-90" : undefined}
						aria-hidden="true"
					/>
				</Button>
				<span className="grid size-5 shrink-0 place-items-center rounded bg-primary/15 text-primary">
					<ShieldCheck className="size-3" aria-hidden="true" />
				</span>
				<Link
					to={`/roles/${role.id}/users`}
					className="font-medium [overflow-wrap:anywhere] hover:underline"
				>
					{role.name}
				</Link>
				{depth > 0 && (
					<span className="hidden shrink-0 rounded-full border px-2 py-0.5 text-xs text-muted-foreground sm:inline">
						Via {via}
					</span>
				)}
			</div>
			{expanded && (
				<InheritedRoles
					roleId={role.id}
					roleName={role.name}
					depth={depth + 1}
				/>
			)}
		</li>
	);
}

function InheritedRoles({
	roleId,
	roleName,
	depth,
}: {
	roleId: string;
	roleName: string;
	depth: number;
}) {
	const inclusions = useRoleInclusions(roleId);
	const indent = { paddingLeft: depth * 20 + 32 };
	if (inclusions.isLoading)
		return <Skeleton className="h-6 w-full" style={indent} />;
	if (inclusions.isError)
		return (
			<p className="text-xs text-destructive" style={indent}>
				Could not load the roles {roleName} inherits from.
			</p>
		);
	const roles = inclusions.data?.includes ?? [];
	if (roles.length === 0)
		return depth === 0 ? null : (
			<p className="text-xs text-muted-foreground" style={indent}>
				Inherits from no other roles.
			</p>
		);
	return (
		<ul aria-label={`Roles ${roleName} inherits from`}>
			{roles.map((role) => (
				<InheritedRole
					key={role.id}
					role={role}
					via={roleName}
					depth={depth}
				/>
			))}
		</ul>
	);
}

/**
 * The roles an assigned role inherits access from, expandable level by level.
 * Renders nothing when the role inherits from no other roles.
 */
export function RoleInheritanceTree({
	roleId,
	roleName,
}: {
	roleId: string;
	roleName: string;
}) {
	const inclusions = useRoleInclusions(roleId);
	const count = inclusions.data?.includes.length ?? 0;
	if (count === 0) return null;
	return (
		<div className="space-y-1">
			<p className="text-xs font-medium text-muted-foreground">
				Inherits From
			</p>
			<InheritedRoles roleId={roleId} roleName={roleName} depth={0} />
		</div>
	);
}
