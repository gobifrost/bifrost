import { useId } from "react";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";

interface FormSharingToggleProps {
	title: string;
	label: string;
	description: string;
	checked: boolean;
	disabled: boolean;
	pendingText?: string | undefined;
	onChange: (checked: boolean) => void;
}

/** A settings row: title (with status badge when the label differs), description, and a trailing switch. */
export function FormSharingToggle({ title, label, description, checked, disabled, pendingText, onChange }: FormSharingToggleProps) {
	const id = useId();
	return (
		<div className="min-w-0 px-[var(--bf-surface-pad)] py-3">
			<label htmlFor={id} className={`flex min-h-11 items-center justify-between gap-4 ${disabled ? "cursor-default" : "cursor-pointer"}`}>
				<span className="min-w-0 space-y-1">
					<span className="flex flex-wrap items-center gap-2 text-sm font-medium">
						{title}
						{label !== title && <Badge aria-hidden="true" variant={checked ? "success" : "secondary"}>{label}</Badge>}
					</span>
					<span id={`${id}-description`} className="block text-sm font-normal text-muted-foreground">{description}</span>
				</span>
				<Switch id={id} aria-label={label} aria-describedby={`${id}-description`} checked={checked} disabled={disabled} onCheckedChange={onChange} className="shrink-0" />
			</label>
			{pendingText && <p role="status" className="pt-1 text-sm text-muted-foreground">{pendingText}</p>}
		</div>
	);
}
