import { X } from "lucide-react";
import {
	InputGroup,
	InputGroupAddon,
	InputGroupButton,
	InputGroupInput,
} from "@/components/ui/input-group";
import { Label } from "@/components/ui/label";
import type { components } from "@/lib/v1";

type ConnectionField = components["schemas"]["ConnectionField"];

interface ConnectionFieldOverridesProps {
	fields: ConnectionField[];
	values: Record<string, string>;
	onChange: (values: Record<string, string>) => void;
	disabled?: boolean;
}

/**
 * Organization-only overrides for managed connection fields. Values remain
 * editable at this boundary, but never render resolved credentials or tokens.
 */
export function ConnectionFieldOverrides({
	fields,
	values,
	onChange,
	disabled = false,
}: ConnectionFieldOverridesProps) {
	const managedFields = fields.filter((field) => field.managed);
	if (managedFields.length === 0) return null;

	function update(key: string, value: string) {
		const next = { ...values };
		if (value) next[key] = value;
		else delete next[key];
		onChange(next);
	}

	return (
		<section
			aria-labelledby="connection-field-overrides-heading"
			className="@container space-y-3 border-t pt-5"
		>
			<div className="space-y-1">
				<h3
					id="connection-field-overrides-heading"
					className="text-sm font-semibold"
				>
					Connection Field Overrides
				</h3>
				<p className="text-sm text-muted-foreground">
					These values apply only to this organization. Clear an
					override to use the mapping again.
				</p>
			</div>
			<div className="divide-y">
				{managedFields.map((field) => {
					const value = values[field.key] ?? "";
					const source = value
						? "Organization override"
						: field.source_integration
							? `Mapped from ${field.source_integration}`
							: "Organization value required";
					return (
						<div
							key={field.key}
							className="grid items-center gap-2 py-3 last:pb-0 @md:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] @md:gap-5"
						>
							<div className="min-w-0 space-y-1 [overflow-wrap:anywhere]">
								<Label
									htmlFor={`connection-override-${field.key}`}
								>
									{field.label}
								</Label>
								<p
									id={`connection-source-${field.key}`}
									className="text-xs text-muted-foreground"
								>
									{source}
								</p>
							</div>
							<InputGroup>
								<InputGroupInput
									id={`connection-override-${field.key}`}
									aria-label={`${field.label} override`}
									aria-describedby={`connection-source-${field.key}`}
									value={value}
									disabled={disabled}
									onChange={(event) =>
										update(field.key, event.target.value)
									}
									placeholder={
										field.source_integration
											? "Optional override"
											: `Enter ${field.label}`
									}
								/>
								{value && (
									<InputGroupAddon
										align="inline-end"
										className="has-[>button]:mr-0"
									>
										<InputGroupButton
											aria-label={`Clear ${field.label} override`}
											disabled={disabled}
											onClick={() =>
												update(field.key, "")
											}
										>
											<X aria-hidden /> Clear
										</InputGroupButton>
									</InputGroupAddon>
								)}
							</InputGroup>
						</div>
					);
				})}
			</div>
		</section>
	);
}
