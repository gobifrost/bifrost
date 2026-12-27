import { useId } from "react";
import { Label } from "@/components/ui/label";
import { OrganizationSelect } from "@/components/forms/OrganizationSelect";
import { GLOBAL_TARGET, orgTarget } from "@/lib/authorization";
import { useAuthorization } from "@/services/authorization";

/** Offers only the scopes where the user can manage event sources. */
export function EventSourceOrganizationField({
	value,
	onChange,
	disabled,
	knownOrganizations,
}: {
	value: string | null;
	onChange: (organizationId: string | null) => void;
	disabled: boolean;
	knownOrganizations?: readonly { id: string; name: string }[];
}) {
	const authorization = useAuthorization();
	const id = useId();

	return (
		<div className="min-w-0 space-y-2">
			<Label htmlFor={id}>Organization</Label>
			<OrganizationSelect
				id={id}
				disabled={disabled}
				triggerClassName="min-h-11 lg:min-h-11"
				value={value}
				onChange={(next) => onChange(next ?? null)}
				showGlobal={authorization.canAt(
					"events.readwrite",
					GLOBAL_TARGET,
				)}
				knownOrganizations={knownOrganizations}
				loadOrganizations={authorization.canAnywhere(
					"organizations.read",
				)}
				filterOrganizations={(organization) =>
					authorization.canAt(
						"events.readwrite",
						orgTarget(organization.id),
					)
				}
			/>
			<p className="text-sm leading-6 text-muted-foreground [overflow-wrap:anywhere]">
				Leave as Global to make this source available to all
				organizations.
			</p>
		</div>
	);
}
