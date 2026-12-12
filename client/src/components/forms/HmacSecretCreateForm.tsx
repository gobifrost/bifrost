import { useId, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { SignedFieldsControl } from "@/components/common/SignedFieldsControl";
import { signedFieldError, type SignedFieldsChoice } from "@/lib/embed-snippet";

interface HmacSecretCreateFormProps {
	name: string;
	secret: string;
	signedFields: SignedFieldsChoice;
	busy: boolean;
	creating: boolean;
	error: boolean;
	onName: (value: string) => void;
	onSecret: (value: string) => void;
	onSignedFields: (value: SignedFieldsChoice) => void;
	onSubmit: (event: FormEvent) => void;
	onCancel: () => void;
}

export function HmacSecretCreateForm({ name, secret, signedFields, busy, creating, error, onName, onSecret, onSignedFields, onSubmit, onCancel }: HmacSecretCreateFormProps) {
	const id = useId();
	return (
		<form aria-label="Create embed secret" aria-busy={creating} onSubmit={onSubmit} className="min-w-0 space-y-4 rounded-[var(--bf-radius-surface)] border bg-muted/20 p-[var(--bf-surface-pad)]">
			<div className="space-y-2"><Label htmlFor={`${id}-name`}>Name</Label><Input id={`${id}-name`} required autoFocus disabled={busy} value={name} onChange={event => onName(event.target.value)} placeholder="e.g., Halo Production" className="min-h-11" /></div>
			<div className="space-y-2"><Label htmlFor={`${id}-secret`}>Secret (optional)</Label><Input id={`${id}-secret`} type="password" autoComplete="new-password" disabled={busy} value={secret} onChange={event => onSecret(event.target.value)} aria-describedby={`${id}-secret-help`} className="min-h-11 font-mono" /><p id={`${id}-secret-help`} className="text-sm text-muted-foreground">Leave blank to generate a new secret.</p></div>
			<SignedFieldsControl value={signedFields} disabled={busy} onChange={onSignedFields} />
			{error && <p role="alert" className="text-sm text-destructive">Could not create the secret. Your entries are still here; try again.</p>}
			{creating && <p role="status" className="text-sm text-muted-foreground">Creating embed secret…</p>}
			<div className="flex flex-wrap gap-2"><Button type="button" variant="outline" className="min-h-11" disabled={busy} onClick={onCancel}>Cancel</Button><Button type="submit" className="min-h-11" disabled={busy || !name.trim() || signedFieldError(signedFields) !== null}>{creating ? "Creating..." : error ? "Retry creation" : "Add"}</Button></div>
		</form>
	);
}
