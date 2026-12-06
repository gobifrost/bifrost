import { ExternalLink } from "lucide-react";
import { Button } from "@/components/ui/button";
import { GLOBAL_TARGET } from "@/lib/authorization";
import { useAuthorization } from "@/services/authorization";

export function WorkloadIdentitySettingsLink({
	allowedUse,
	tokenEndpoint,
	scope,
}: {
	allowedUse?: {
		kind: "integration" | "mcp";
		organizationId?: string | null;
		resourceUrl?: string | null;
	};
	tokenEndpoint?: string | null;
	scope?: string | null;
}) {
	const { canAt } = useAuthorization();
	if (
		!canAt("settings.read", GLOBAL_TARGET) ||
		!canAt("workloadidentities.readwrite", GLOBAL_TARGET)
	)
		return null;

	const params = new URLSearchParams({ add: "1" });
	if (allowedUse?.kind) params.set("kind", allowedUse.kind);
	if (allowedUse?.organizationId) params.set("organization", allowedUse.organizationId);
	if (allowedUse?.resourceUrl) params.set("resourceUrl", allowedUse.resourceUrl);
	if (tokenEndpoint) params.set("tokenEndpoint", tokenEndpoint);
	if (scope !== undefined && scope !== null) params.set("scope", scope);
	return (
		<Button asChild variant="link" size="sm">
			<a
				href={`/settings/workload-identities?${params}`}
				target="_blank"
				rel="noopener noreferrer"
			>
				Add Workload Identity
				<ExternalLink aria-hidden="true" />
				<span className="sr-only"> (opens in a new tab)</span>
			</a>
		</Button>
	);
}
