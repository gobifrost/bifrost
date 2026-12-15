import { useId } from "react";
import { CircleAlert } from "lucide-react";
import type { components } from "@/lib/v1";

export type SolutionMissingPermission = components["schemas"]["SolutionMissingPermission"];

export function SolutionPermissionFailure({ missing }: { missing: SolutionMissingPermission[] }) {
	const statusHeading = useId();
	return (
		<section aria-labelledby={statusHeading} className="space-y-3">
			<div role="alert" className="flex gap-2.5">
				<CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-destructive" />
				<div>
					<h2 id={statusHeading} className="font-semibold">
						Installation Blocked
					</h2>
					<p className="mt-0.5 text-muted-foreground">
						You’re missing {missing.length} {missing.length === 1 ? "permission" : "permissions"}. No changes were made.
					</p>
				</div>
			</div>
			<ul aria-label="Missing Permissions" className="max-h-[min(38dvh,19rem)] divide-y overflow-auto rounded-md border">
				{missing.map((permission) => (
					<li key={permission.id} className="space-y-1 px-3.5 py-2.5">
						<div className="flex flex-wrap items-baseline justify-between gap-x-3">
							<p className="font-medium">{permission.name}</p>
							<p className="break-words text-xs text-muted-foreground">{permission.scope}</p>
						</div>
						<ul aria-label={`Changes requiring ${permission.name}`} className="space-y-0.5 text-xs leading-relaxed text-muted-foreground">
							{permission.changes.map((change) => (
								<li className="break-words" key={change.id}>{change.description}</li>
							))}
						</ul>
					</li>
				))}
			</ul>
			<p className="text-xs leading-relaxed text-muted-foreground">
				Ask someone who already has these permissions to install this Solution.
			</p>
		</section>
	);
}
