import { ChevronRight, CornerDownRight, ExternalLink, GitBranch } from "lucide-react";
import { Link } from "react-router-dom";
import { MarkdownContent } from "@/components/common/MarkdownContent";
import { cn } from "@/lib/utils";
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
	const taskText = typeof task === "string" ? task.trim() : "";
	const linkLabel = `Open ${agent_name} run in a new tab`;

	const statusText = status.replaceAll("_", " ");
	const settled = status === "completed" || status === "failed" || status === "cancelled";

	return (
		<Collapsible className="mx-4 min-w-0 py-0.5">
			<div className="flex min-w-0 items-center gap-1 text-muted-foreground">
				<CollapsibleTrigger asChild>
					<button
						type="button"
						aria-label={`${agent_name} ${statusText}`}
						className="group flex min-h-7 min-w-0 items-center gap-1.5 rounded-sm text-left text-xs hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring [@media(pointer:coarse)]:min-h-11"
					>
						<GitBranch aria-hidden="true" className="size-3.5 shrink-0 text-primary" />
						<span className="truncate">
							{status === "completed" ? "Consulted " : ""}
							<span className="font-medium text-foreground">{agent_name}</span>
						</span>
						{status !== "completed" && <span className="shrink-0 capitalize">· {statusText}</span>}
						<ChevronRight aria-hidden="true" className="size-3 shrink-0 group-data-[state=open]:rotate-90" />
					</button>
				</CollapsibleTrigger>
				{canOpenRun && (
					<Link
						to={`/agents/${agent_id}/runs/${run_id}`}
						target="_blank"
						rel="noopener noreferrer"
						aria-label={linkLabel}
						title={linkLabel}
						className="inline-flex size-7 shrink-0 items-center justify-center rounded-sm hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring [@media(pointer:coarse)]:size-11"
					>
						<ExternalLink aria-hidden="true" className="size-3" />
					</Link>
				)}
			</div>
			<CollapsibleContent role="region" aria-label={`${agent_name} details`}>
				<div className="mb-2 ml-1.5 mt-0.5 border-l border-border/70 pl-3">
					{taskText && (
						<p className="mb-1 flex items-baseline gap-1.5 text-xs leading-5 text-muted-foreground">
							<CornerDownRight aria-hidden="true" className="size-3 shrink-0 self-start mt-1" />
							<span className="sr-only">Assignment</span>
							<span className="whitespace-pre-wrap break-words">{taskText}</span>
						</p>
					)}
					<div className={cn("text-sm leading-5", error && "text-destructive")}>
						<span className="sr-only">{error ? "Error" : `Reply from ${agent_name}`}</span>
						<MarkdownContent content={error || response || (settled ? "No result was recorded for this run." : "Waiting for a reply…")} />
					</div>
				</div>
			</CollapsibleContent>
		</Collapsible>
	);
}
