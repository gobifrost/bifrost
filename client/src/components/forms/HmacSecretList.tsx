import { useId } from "react";
import { Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { RecordActionsMenu } from "@/components/common/RecordActionsMenu";
import { DropdownMenuItem } from "@/components/ui/dropdown-menu";
import { signedFieldsLabel } from "@/lib/embed-snippet";
import type { components } from "@/lib/v1";

export type HmacSecretSummary = Omit<
	components["schemas"]["EmbedSecretResponse"],
	"hmac_scheme"
>;

function HmacSecretRow({ secret, disabled, onToggle, onDelete }: { secret: HmacSecretSummary; disabled: boolean; onToggle: () => void; onDelete: () => void }) {
	const id = useId();
	return (
		<li className="flex min-w-0 items-center gap-3 px-[var(--bf-surface-pad)] py-2">
			<div className="min-w-0 flex-1 space-y-1">
				<p className="text-sm font-medium [overflow-wrap:anywhere]">{secret.name}</p>
				<div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
					<span>Created {new Date(secret.created_at).toLocaleDateString()}</span>
					<Badge variant="outline" className="[overflow-wrap:anywhere]">{signedFieldsLabel(secret.signed_field)}</Badge>
				</div>
			</div>
			<label htmlFor={`${id}-active`} className={`flex min-h-11 shrink-0 items-center gap-2 text-xs ${disabled ? "cursor-default" : "cursor-pointer"}`}>
				<span aria-hidden="true" className={secret.is_active ? "font-medium text-[var(--bf-success)]" : "text-muted-foreground"}>{secret.is_active ? "Active" : "Inactive"}</span>
				<Switch id={`${id}-active`} aria-label={`${secret.name} active`} checked={secret.is_active} disabled={disabled} onCheckedChange={onToggle} />
			</label>
			<RecordActionsMenu label={`More actions for ${secret.name}`}>
				<DropdownMenuItem
					variant="destructive"
					className="min-h-11"
					disabled={disabled}
					onSelect={(event) => {
						event.preventDefault();
						onDelete();
					}}
					aria-label={`Delete ${secret.name}`}
				>
					<Trash2 aria-hidden="true" className="size-4" />
					Delete
				</DropdownMenuItem>
			</RecordActionsMenu>
		</li>
	);
}

export function HmacSecretList({
	secrets,
	loading,
	busy = false,
	error,
	errorDetail,
	onRetry,
	onToggle,
	onDelete,
}: {
	secrets: HmacSecretSummary[];
	loading: boolean;
	busy?: boolean;
	error: boolean;
	errorDetail?: string | undefined;
	onRetry: () => void;
	onToggle: (secret: HmacSecretSummary) => void;
	onDelete: (secret: HmacSecretSummary) => void;
}) {
	return (
		<section aria-label="HMAC secrets" className="min-w-0 space-y-3">
			{error && (
				<div className="flex flex-col gap-3 rounded-[var(--bf-radius-surface)] border border-[color:var(--bf-danger-soft)] p-[var(--bf-surface-pad)] sm:flex-row sm:items-center sm:justify-between">
					<p role="alert" className="text-sm">
						Embed secrets could not be loaded.
						{errorDetail ? ` ${errorDetail}` : ""}
						{secrets.length > 0
							? " Showing the last available records."
							: " Retry to check which secrets are configured."}
					</p>
					<Button
						type="button"
						variant="outline"
						className="min-h-11 shrink-0"
						disabled={loading || busy}
						onClick={onRetry}
					>
						{loading ? "Retrying…" : "Retry embed secrets"}
					</Button>
				</div>
			)}
			{busy && !loading && (
				<p role="status" className="text-sm text-muted-foreground">
					Updating embed secrets…
				</p>
			)}
			{loading && (
				<p role="status" className="text-sm text-muted-foreground">
					{secrets.length
						? "Refreshing embed secrets…"
						: "Loading embed secrets…"}
				</p>
			)}
			{!loading && !error && !secrets.length && (
				<div className="rounded-[var(--bf-radius-surface)] border border-dashed px-[var(--bf-surface-pad)] py-6 text-center text-sm text-muted-foreground">
					<p>No embed secrets configured.</p>
					<p className="mt-1">Create a secret to enable iframe embedding.</p>
				</div>
			)}
			{secrets.length > 0 && (
				<ul className="min-w-0 divide-y rounded-[var(--bf-radius-surface)] border">
					{secrets.map((secret) => (
						<HmacSecretRow
							key={secret.id}
							secret={secret}
							disabled={loading || busy}
							onToggle={() => onToggle(secret)}
							onDelete={() => onDelete(secret)}
						/>
					))}
				</ul>
			)}
		</section>
	);
}
