import { ExternalLink } from "lucide-react";
import { Button } from "@/components/ui/button";
import { GLOBAL_TARGET } from "@/lib/authorization";
import { useAuthorization } from "@/services/authorization";

export function WorkloadIdentitySettingsLink({
	organizationId,
}: {
	organizationId?: string | null;
}) {
	const { canAt } = useAuthorization();
	if (
		!canAt("settings.read", GLOBAL_TARGET) ||
		!canAt("workloadidentities.readwrite", GLOBAL_TARGET)
	)
		return null;

	const params = new URLSearchParams({ add: "1" });
	if (organizationId) params.set("organization", organizationId);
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
