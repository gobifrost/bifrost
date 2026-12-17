import { useId, useState } from "react";

import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

function splitScopes(value: string): string[] {
	return [...new Set(value.split(/[\s,]+/).filter(Boolean))];
}

interface MCPServerScopePickerProps {
	advertisedScopes: string[];
	requestedScopes: string[];
	onChange: (scopes: string[]) => void;
	disabled?: boolean;
}

/**
 * Separates what a provider advertises from the subset an administrator
 * approves Bifrost to request. Empty is intentional: OAuth providers can
 * apply their own default scopes when no explicit permission is requested.
 */
export function MCPServerScopePicker({
	advertisedScopes,
	requestedScopes,
	onChange,
	disabled = false,
}: MCPServerScopePickerProps) {
	const filterId = useId();
	const additionalId = useId();
	const [filter, setFilter] = useState("");
	const advertised = [...new Set(advertisedScopes)];
	const advertisedSet = new Set(advertised);
	const selected = new Set(requestedScopes);
	const additionalScopes = requestedScopes.filter(
		(scope) => !advertisedSet.has(scope),
	);
	const [additionalInput, setAdditionalInput] = useState(
		additionalScopes.join(" "),
	);
	const visibleScopes = advertised.filter((scope) =>
		scope.toLocaleLowerCase().includes(filter.toLocaleLowerCase()),
	);

	function toggleScope(scope: string, checked: boolean) {
		if (checked) {
			onChange([...requestedScopes, scope]);
			return;
		}
		onChange(requestedScopes.filter((item) => item !== scope));
	}

	function updateAdditionalScopes(value: string) {
		setAdditionalInput(value);
		const selectedAdvertised = requestedScopes.filter((scope) =>
			advertisedSet.has(scope),
		);
		onChange([...selectedAdvertised, ...splitScopes(value)]);
	}

	return (
		<section
			aria-labelledby="requested-oauth-permissions"
			className="space-y-3"
		>
			<div className="space-y-1">
				<h3
					id="requested-oauth-permissions"
					className="text-sm font-semibold"
				>
					Requested OAuth Permissions
				</h3>
				<p className="text-xs leading-5 text-muted-foreground">
					{advertised.length === 1
						? "1 provider permission available"
						: `${advertised.length} provider permissions available`}
					. Select only the permissions this server needs. Bifrost
					starts with none selected.
				</p>
			</div>

			{advertised.length > 8 && (
				<div className="space-y-2">
					<Label htmlFor={filterId}>
						Filter provider permissions
					</Label>
					<Input
						id={filterId}
						value={filter}
						onChange={(event) => setFilter(event.target.value)}
						placeholder="Find a permission"
						disabled={disabled}
					/>
				</div>
			)}

			{advertised.length > 0 && (
				<div className="max-h-64 space-y-1 overflow-y-auto rounded-md border border-border/70 p-2">
					{visibleScopes.map((scope) => {
						const scopeId = `${filterId}-${scope}`;
						return (
							<label
								key={scope}
								htmlFor={scopeId}
								className="flex min-h-11 cursor-pointer items-center gap-3 rounded px-2 font-mono text-xs hover:bg-muted/70"
							>
								<Checkbox
									id={scopeId}
									checked={selected.has(scope)}
									onCheckedChange={(checked) =>
										toggleScope(scope, checked === true)
									}
									disabled={disabled}
									aria-label={`Request scope ${scope}`}
								/>
								<span>{scope}</span>
							</label>
						);
					})}
					{visibleScopes.length === 0 && (
						<p className="px-2 py-1 text-xs text-muted-foreground">
							No provider permissions match this filter.
						</p>
					)}
				</div>
			)}

			<div className="space-y-2">
				<Label htmlFor={additionalId}>
					Additional Requested Scopes
				</Label>
				<Textarea
					id={additionalId}
					value={additionalInput}
					onChange={(event) =>
						updateAdditionalScopes(event.target.value)
					}
					placeholder="Enter scopes separated by spaces"
					rows={2}
					disabled={disabled}
				/>
				<p className="text-xs leading-5 text-muted-foreground">
					Use only for a provider-documented permission that discovery
					did not advertise.
				</p>
			</div>
		</section>
	);
}
