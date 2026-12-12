import { useId } from "react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { signedFieldError, type SignedFieldsChoice } from "@/lib/embed-snippet";

export function SignedFieldsControl({
	value,
	onChange,
	disabled = false,
	legend = "Signed Fields",
}: {
	value: SignedFieldsChoice;
	onChange: (value: SignedFieldsChoice) => void;
	disabled?: boolean;
	legend?: string;
}) {
	const id = useId();
	const fieldTyped = value.field.trim() !== "";
	const error = fieldTyped ? signedFieldError(value) : null;
	return (
		<fieldset className="min-w-0 space-y-2" disabled={disabled}>
			<legend className="text-sm font-medium">{legend}</legend>
			<RadioGroup
				aria-label={legend}
				value={value.mode}
				disabled={disabled}
				onValueChange={(mode) => onChange({ ...value, mode: mode as SignedFieldsChoice["mode"] })}
				className="flex flex-wrap gap-x-6 gap-y-1"
			>
				<label htmlFor={`${id}-all`} className="flex min-h-11 cursor-pointer items-center gap-2 text-sm">
					<RadioGroupItem id={`${id}-all`} value="all" />
					All Fields
				</label>
				<label htmlFor={`${id}-one`} className="flex min-h-11 cursor-pointer items-center gap-2 text-sm">
					<RadioGroupItem id={`${id}-one`} value="one" />
					One Field
				</label>
			</RadioGroup>
			{value.mode === "all" ? (
				<p className="text-sm text-muted-foreground">Every link value is signed and verified.</p>
			) : (
				<div className="space-y-2">
					<Label htmlFor={`${id}-field`}>Field Name</Label>
					<Input
						id={`${id}-field`}
						value={value.field}
						disabled={disabled}
						placeholder="agent_id"
						aria-invalid={error ? true : undefined}
						aria-describedby={`${id}-field-help`}
						onChange={(event) => onChange({ ...value, field: event.target.value })}
						className="min-h-11"
					/>
					<p id={`${id}-field-help`} className="text-sm text-muted-foreground">
						Only this field is verified. Other link values are untrusted.
					</p>
					{error && (
						<p role="alert" className="text-sm text-destructive">
							{error}
						</p>
					)}
				</div>
			)}
		</fieldset>
	);
}
