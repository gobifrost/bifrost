/**
 * Reference rows and table shared by the Tables and Files policy reference
 * panels. Both policy kinds evaluate against the same calling user and the same
 * functions, so these rows live here once.
 *
 * Sourced from `api/src/models/contracts/policies.py` (KNOWN_USER_FIELDS) and
 * `api/shared/policies/functions.py` (FUNCTIONS). Keep them in sync.
 */

export interface PolicyReferenceRow {
	term: string;
	def: string;
}

export const POLICY_USER_FIELDS: PolicyReferenceRow[] = [
	{ term: "user_id", def: "UUID of the calling user." },
	{ term: "email", def: "Email address of the calling user." },
	{ term: "organization_id", def: "Org UUID the user belongs to." },
	{
		term: "is_platform_admin",
		def: "Boolean. True when the user holds the Platform Admin role.",
	},
	{
		term: "is_provider_org",
		def: "Boolean. True when the user belongs to the provider organization (platform staff). Together with is_platform_admin, grants cross-org / global scope.",
	},
	{
		term: "is_external",
		def: "Boolean. True for external users (guests / portal-external principals). Typically used in deny/restrict positions — external users are the population you usually write restrictive rules for.",
	},
	{ term: "role_ids", def: "List of role UUIDs the user holds." },
	{ term: "role_names", def: "List of role names the user holds." },
];

export const POLICY_FUNCTIONS: PolicyReferenceRow[] = [
	{
		term: "has_role(role_name)",
		def: "True when the calling user has a role whose name matches the literal string argument.",
	},
];

export function PolicyReferenceTable({
	title,
	rows,
}: {
	title: string;
	rows: PolicyReferenceRow[];
}) {
	return (
		<section className="space-y-2">
			<h4 className="text-sm font-semibold">{title}</h4>
			<dl className="grid grid-cols-1 gap-x-3 gap-y-1 text-sm sm:grid-cols-[max-content_minmax(0,1fr)]">
				{rows.map((row) => (
					<div key={row.term} className="contents">
						<dt className="pt-0.5 font-mono text-xs text-muted-foreground">
							{row.term}
						</dt>
						<dd className="mb-3 min-w-0 [overflow-wrap:anywhere] sm:mb-0">
							{row.def}
						</dd>
					</div>
				))}
			</dl>
		</section>
	);
}
