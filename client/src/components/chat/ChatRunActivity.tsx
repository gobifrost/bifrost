import { useId, useState } from "react";
import { ChevronRight } from "lucide-react";

import { cn } from "@/lib/utils";

export function formatRunDuration(durationMs?: number | null): string {
	if (!durationMs || durationMs < 1000) return "less than a second";
	const totalSeconds = Math.round(durationMs / 1000);
	const minutes = Math.floor(totalSeconds / 60);
	const seconds = totalSeconds % 60;
	if (minutes === 0) return `${seconds}s`;
	return seconds === 0 ? `${minutes}m` : `${minutes}m ${seconds}s`;
}

export function getActiveRunLabel(
	toolName?: string | null,
	toolInput?: Record<string, unknown> | null,
): string {
	if (!toolName) return "Thinking…";
	if (toolName === "delegate_to_specialist" || toolName.startsWith("delegate_to_")) {
		return "Consulting a specialist…";
	}
	if (toolName.startsWith("create_") && toolName.endsWith("_artifact")) {
		if (toolName === "create_image_artifact") return "Generating image…";
		if (toolName === "create_video_artifact") {
			return "Starting video generation…";
		}
		const rawFormat = String(toolInput?.format ?? "").toLowerCase();
		const filename = String(toolInput?.filename ?? "");
		const extension = filename.includes(".")
			? filename.split(".").pop()?.toLowerCase()
			: "";
		const format = rawFormat || extension || "file";
		const formatLabels: Record<string, string> = {
			html: "HTML",
			pdf: "PDF",
			docx: "DOCX",
			xlsx: "XLSX",
			csv: "CSV",
			json: "JSON",
			markdown: "Markdown",
			md: "Markdown",
			text: "text file",
			txt: "text file",
		};
		return `Generating ${formatLabels[format] || format}…`;
	}
	const friendlyName = toolName.replaceAll("_", " ");
	return `Running ${friendlyName}…`;
}

export function ChatRunActivity({
	isActive,
	durationMs,
	activeLabel = "Thinking…",
	children,
}: {
	isActive: boolean;
	durationMs?: number | null;
	activeLabel?: string;
	children?: React.ReactNode;
}) {
	const [isExpanded, setIsExpanded] = useState(false);
	const detailsId = useId();
	const hasDetails = Boolean(children);
	const label = isActive
		? activeLabel
		: `Worked for ${formatRunDuration(durationMs)}`;

	return (
		<div className="mx-4 py-0.5 text-xs text-muted-foreground" aria-live={isActive ? "polite" : undefined}>
			{hasDetails ? (
				<button
					type="button"
					onClick={() => setIsExpanded((value) => !value)}
					aria-expanded={isExpanded}
					aria-controls={detailsId}
					className="flex min-h-7 max-w-full items-center gap-1.5 rounded-sm text-left hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
				>
					<ChevronRight aria-hidden="true" className={cn("size-3.5 shrink-0", isExpanded && "rotate-90")} />
					<span className={cn("break-words tabular-nums", isActive && "chat-activity-shimmer")}>{label}</span>
				</button>
			) : (
				<span className={cn("inline-block py-1 tabular-nums", isActive && "chat-activity-shimmer")}>{label}</span>
			)}
			{hasDetails && (
				<div
					id={detailsId}
					aria-hidden={!isExpanded}
					inert={!isExpanded ? true : undefined}
					className={cn(
						"grid w-full transition-[grid-template-rows,opacity] motion-reduce:transition-none",
						isExpanded
							? "grid-rows-[1fr] opacity-100 duration-300 ease-[cubic-bezier(0.16,1,0.3,1)]"
							: "pointer-events-none grid-rows-[0fr] opacity-0 duration-200 ease-out",
					)}
				>
					{/* Keep focus/scrollIntoView from scrolling the clipped content
					 * while the grid expands and moving a tool under the pointer. */}
					<div className="min-h-0 overflow-clip">
						<div className="my-1 ml-1.5 border-l border-border pl-3 text-sm leading-6 text-foreground">
							{children}
						</div>
					</div>
				</div>
			)}
		</div>
	);
}
