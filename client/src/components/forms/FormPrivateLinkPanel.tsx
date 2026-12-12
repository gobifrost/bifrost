import { Check, Copy, ExternalLink } from "lucide-react";
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "@/components/ui/input-group";
import { ShareSection } from "./ShareSection";

export function FormPrivateLinkPanel({ url, copied, onCopy }: { url: string; copied: boolean; onCopy: () => void }) {
	return (
		<ShareSection title="Private Link" description="Recipients must sign in and already have access to this form.">
			<InputGroup>
				<InputGroupInput aria-label="Private form link" readOnly value={url} onFocus={event => event.currentTarget.select()} />
				<InputGroupAddon align="inline-end">
					<InputGroupButton size="sm" variant="secondary" onClick={onCopy} aria-label="Copy private link">{copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}{copied ? "Copied" : "Copy"}</InputGroupButton>
					<InputGroupButton size="icon-sm" asChild><a href={url} target="_blank" rel="noreferrer" aria-label="Open private link" title="Open Link"><ExternalLink aria-hidden="true" /></a></InputGroupButton>
				</InputGroupAddon>
			</InputGroup>
			{copied && <p role="status" className="sr-only">Private link copied</p>}
		</ShareSection>
	);
}
