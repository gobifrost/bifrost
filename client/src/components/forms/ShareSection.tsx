import { useId, type ReactNode } from "react";
import { ChevronDown } from "lucide-react";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";

/** Titled block used by every sharing panel: heading, one-sentence description, optional action, content. */
export function ShareSection({ title, description, action, children }: { title: string; description?: ReactNode; action?: ReactNode; children?: ReactNode }) {
	const id = useId();
	return (
		<section aria-labelledby={id} className="min-w-0 space-y-3">
			<div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
				<div className="min-w-0 space-y-1">
					<h3 id={id} className="text-sm font-semibold">{title}</h3>
					{description && <p className="text-sm text-muted-foreground">{description}</p>}
				</div>
				{action && <div className="shrink-0">{action}</div>}
			</div>
			{children}
		</section>
	);
}

/** One bordered surface whose children are separated by hairlines; each child is a settings row. */
export function SettingsGroup({ children }: { children: ReactNode }) {
	return <div className="min-w-0 divide-y overflow-hidden rounded-[var(--bf-radius-surface)] border">{children}</div>;
}

/** Secondary, collapsed-by-default content such as example code. */
export function ShareDisclosure({ title, description, open, onOpenChange, children }: { title: string; description: string; open: boolean; onOpenChange: (open: boolean) => void; children: ReactNode }) {
	return (
		<div className="min-w-0 rounded-[var(--bf-radius-surface)] border bg-muted/20">
			<Collapsible open={open} onOpenChange={onOpenChange}>
				<CollapsibleTrigger asChild>
					<button type="button" className="flex min-h-11 w-full items-center justify-between gap-3 px-[var(--bf-surface-pad)] py-3 text-left outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring">
						<span className="min-w-0 space-y-1">
							<span className="block text-sm font-medium">{title}</span>
							<span className="block text-sm text-muted-foreground">{description}</span>
						</span>
						<ChevronDown aria-hidden="true" className={`size-4 shrink-0 transition-transform duration-[var(--bf-motion-disclosure)] motion-reduce:transition-none ${open ? "rotate-180" : ""}`} />
					</button>
				</CollapsibleTrigger>
				<CollapsibleContent>
					<div className="min-w-0 space-y-4 border-t p-[var(--bf-surface-pad)]">{children}</div>
				</CollapsibleContent>
			</Collapsible>
		</div>
	);
}
