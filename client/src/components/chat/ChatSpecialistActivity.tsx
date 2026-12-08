import { Bot, ChevronRight, ExternalLink } from "lucide-react";
import { Link } from "react-router-dom";
import { MarkdownContent } from "@/components/common/MarkdownContent";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import type { components } from "@/lib/v1";

interface Props {
	activity: components["schemas"]["SubagentActivity"];
	task: unknown;
	result: unknown;
	canOpenRun: boolean;
}

export function ChatSpecialistActivity({ activity, task, result, canOpenRun }: Props) {
	const { agent_id, agent_name, run_id, status } = activity;
	const record = result && typeof result === "object" ? result : null;
	const error = record && "error" in record && typeof record.error === "string" ? record.error : null;
	const response = record && "response" in record && typeof record.response === "string" ? record.response : null;
	const linkLabel = `Open ${agent_name} run in a new tab`;

	return (
		<Collapsible className="mx-4 min-w-0">
			<div className="flex min-w-0 items-center gap-1 text-muted-foreground">
				<CollapsibleTrigger asChild>
					<Button variant="ghost" size="sm" className="min-w-0 shrink">
						<ChevronRight aria-hidden="true" className="size-3.5 shrink-0 group-aria-expanded/button:rotate-90" />
						<Bot aria-hidden="true" className="size-4 shrink-0" />
						<span className="truncate font-medium">{agent_name}</span>
						<span className="shrink-0 text-xs capitalize">{status.replaceAll("_", " ")}</span>
					</Button>
				</CollapsibleTrigger>
				{canOpenRun && (
					<Button asChild variant="ghost" size="icon-sm">
						<Link
							to={`/agents/${agent_id}/runs/${run_id}`}
							target="_blank"
							rel="noopener noreferrer"
							aria-label={linkLabel}
							title={linkLabel}
						>
							<ExternalLink aria-hidden="true" className="size-3.5" />
						</Link>
					</Button>
				)}
			</div>
			<CollapsibleContent role="region" aria-label={`${agent_name} details`}>
				<div className="mb-2 ml-4 space-y-2 border-l pl-4 text-sm">
					{typeof task === "string" && task.trim() && (
						<div>
							<p className="text-xs font-medium text-muted-foreground">Task</p>
							<p className="whitespace-pre-wrap break-words">{task}</p>
						</div>
					)}
					<div>
						<p className="text-xs font-medium text-muted-foreground">{error ? "Error" : "Result"}</p>
						<MarkdownContent content={error || response || "No result was recorded for this run."} />
					</div>
				</div>
			</CollapsibleContent>
		</Collapsible>
	);
}
