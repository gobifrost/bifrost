import { useEffect, useRef } from "react";
import {
	ArrowDown,
	ArrowUp,
	Clock,
	GripVertical,
	MessageSquare,
	MoreVertical,
	Pin,
	Tag,
	Trash2,
} from "lucide-react";
import {
	draggable,
	dropTargetForElements,
} from "@atlaskit/pragmatic-drag-and-drop/element/adapter";
import { combine } from "@atlaskit/pragmatic-drag-and-drop/combine";
import { Button } from "@/components/ui/button";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import type { ConversationSummary } from "@/hooks/useChat";

// Format relative time
const formatTime = (dateStr: string) => {
	const date = new Date(dateStr);
	const now = new Date();
	const diffMs = now.getTime() - date.getTime();
	const diffMins = Math.floor(diffMs / 60000);
	const diffHours = Math.floor(diffMs / 3600000);
	const diffDays = Math.floor(diffMs / 86400000);

	if (diffMins < 1) return "now";
	if (diffMins < 60) return `${diffMins}m`;
	if (diffHours < 24) return `${diffHours}h`;
	if (diffDays < 7) return `${diffDays}d`;
	return date.toLocaleDateString();
};

export function ConversationRecord({
	conversation: conv,
	active,
	onSelect,
	onDelete,
	work,
	spaceName,
	drag,
}: {
	conversation: ConversationSummary;
	active: boolean;
	onSelect: (conversation: ConversationSummary) => void;
	onDelete: (conversation: ConversationSummary) => void;
	work?: {
		nextUp: boolean;
		snoozed?: boolean;
		label?: string | null;
		onToggleNextUp: () => void;
		onOpenSnooze: () => void;
		onClearSnooze: () => void;
		onSetLabel: () => void;
		onMoveEarlier?: () => void;
		onMoveLater?: () => void;
	};
	spaceName?: string;
	drag?: { onDrop: (sourceId: string, targetId: string) => void };
}) {
	const title = conv.title || conv.agent_name || "Untitled";
	const snoozed = work?.snoozed;
	const rowRef = useRef<HTMLDivElement>(null);
	const dragHandleRef = useRef<HTMLButtonElement>(null);

	useEffect(() => {
		const row = rowRef.current;
		const handle = dragHandleRef.current;
		if (!row || !handle || !drag) return;
		return combine(
			draggable({
				element: row,
				dragHandle: handle,
				getInitialData: () => ({ conversationId: conv.id }),
			}),
			dropTargetForElements({
				element: row,
				canDrop: ({ source }) => source.data.conversationId !== conv.id,
				onDrop: ({ source }) => {
					const sourceId = source.data.conversationId;
					if (typeof sourceId === "string") drag.onDrop(sourceId, conv.id);
				},
			}),
		);
	}, [conv.id, drag]);

	return (
		<div
			ref={rowRef}
			className={cn(
				"group relative flex items-start rounded-[var(--bf-radius-control)] transition-colors motion-reduce:transition-none hover:bg-accent",
				active && "bg-accent",
			)}
		>
			<button
				type="button"
				aria-current={active ? "page" : undefined}
				aria-label={`Open ${title}`}
				className="flex min-h-8 min-w-0 flex-1 items-start gap-2 rounded-[var(--bf-radius-control)] px-2 py-1.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring [@media(pointer:coarse)]:min-h-11 [@media(hover:hover)_and_(pointer:fine)]:pr-10"
				onClick={() => onSelect(conv)}
			>
				<MessageSquare className="h-4 w-4 mt-1 text-muted-foreground shrink-0" />
				<div className="flex-1 min-w-0">
					<div className="flex min-w-0 items-center gap-2">
						<span className="min-w-0 flex-1 truncate text-sm font-medium">
							{title}
						</span>
						<span className="shrink-0 text-xs text-muted-foreground [@media(hover:hover)_and_(pointer:fine)]:absolute [@media(hover:hover)_and_(pointer:fine)]:right-2 [@media(hover:hover)_and_(pointer:fine)]:top-2 [@media(hover:hover)_and_(pointer:fine)]:transition-opacity group-hover:opacity-0 group-focus-within:opacity-0">
							{formatTime(conv.updated_at)}
						</span>
					</div>
					{(spaceName || conv.agent_name || work?.label) && (
						<p className="truncate text-xs leading-5 text-muted-foreground">
							{[spaceName || conv.agent_name, work?.label]
								.filter(Boolean)
								.join(" · ")}
						</p>
					)}
				</div>
			</button>
			<DropdownMenu>
				<DropdownMenuTrigger asChild>
					<Button
						variant="ghost"
						size="icon-sm"
						className="size-9 shrink-0 [@media(pointer:coarse)]:size-11 [@media(hover:hover)_and_(pointer:fine)]:absolute [@media(hover:hover)_and_(pointer:fine)]:right-0 [@media(hover:hover)_and_(pointer:fine)]:top-0 [@media(hover:hover)_and_(pointer:fine)]:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100"
						aria-label={`Chat actions for ${title}`}
					>
						<MoreVertical className="h-4 w-4" />
					</Button>
				</DropdownMenuTrigger>
				<DropdownMenuContent align="end">
					{work && (
						<>
							<DropdownMenuItem onSelect={work.onToggleNextUp}>
								<Pin />{" "}
								{work.nextUp
									? "Remove from Next Up"
									: "Add to Next Up"}
							</DropdownMenuItem>
							{snoozed ? (
								<DropdownMenuItem onSelect={work.onClearSnooze}>
									<Clock /> Unsnooze Chat
								</DropdownMenuItem>
							) : (
								<DropdownMenuItem onSelect={work.onOpenSnooze}>
									<Clock /> Snooze…
								</DropdownMenuItem>
							)}
							<DropdownMenuItem onSelect={work.onSetLabel}>
								<Tag /> Set Label
							</DropdownMenuItem>
							{work.onMoveEarlier && (
								<DropdownMenuItem onSelect={work.onMoveEarlier}>
									<ArrowUp /> Move Earlier
								</DropdownMenuItem>
							)}
							{work.onMoveLater && (
								<DropdownMenuItem onSelect={work.onMoveLater}>
									<ArrowDown /> Move Later
								</DropdownMenuItem>
							)}
						</>
					)}
					<DropdownMenuItem
						variant="destructive"
						onSelect={() => onDelete(conv)}
					>
						<Trash2 /> Delete Chat
					</DropdownMenuItem>
				</DropdownMenuContent>
			</DropdownMenu>
			{drag && (
				<Button
					ref={dragHandleRef}
					type="button"
					variant="ghost"
					size="icon-sm"
					aria-label={`Reorder ${title}`}
					title="Drag to reorder. Use Chat Actions to move by keyboard."
					className="absolute right-8 top-0 hidden size-8 cursor-grab active:cursor-grabbing [@media(pointer:fine)]:inline-flex [@media(hover:hover)_and_(pointer:fine)]:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100"
				>
					<GripVertical className="size-3.5" />
				</Button>
			)}
		</div>
	);
}
