import { ChatSource } from "./ChatSource";
import { useEffect, useRef } from "react";
import {
	ArrowDown,
	ArrowUp,
	Bot,
	Clock,
	Copy,
	FolderInput,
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
	ContextMenu,
	ContextMenuContent,
	ContextMenuItem,
	ContextMenuSeparator,
	ContextMenuSub,
	ContextMenuSubContent,
	ContextMenuSubTrigger,
	ContextMenuTrigger,
} from "@/components/ui/context-menu";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuSeparator,
	DropdownMenuSub,
	DropdownMenuSubContent,
	DropdownMenuSubTrigger,
	DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import type { ConversationSummary } from "@/hooks/useChat";
import { toast } from "sonner";

import { ChatSpaceDestinations } from "./ChatConversationSpaceMenu";
import { ChatSpaceMark } from "./ChatSpaceMark";
import type { ChatSpace } from "./useChatSpaces";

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
	work: controls,
	space,
	drag,
}: {
	conversation: ConversationSummary;
	active: boolean;
	onSelect: (conversation: ConversationSummary) => void;
	onDelete: (conversation: ConversationSummary) => void;
	work?: {
		nextUp: boolean;
		snoozed?: boolean;
		deferUntil?: string | null;
		label?: string | null;
		onToggleNextUp: () => void;
		onOpenSnooze: () => void;
		onClearSnooze: () => void;
		onSetLabel: () => void;
		onMoveEarlier?: () => void;
		onMoveLater?: () => void;
	};
	space?: ChatSpace;
	drag?: { onDrop: (sourceId: string, targetId: string) => void };
}) {
	const work = conv.read_only ? undefined : controls;
	const title = conv.title || conv.agent_name || "Untitled";
	const snoozed = work?.snoozed;
	const context = conv.read_only
		? conv.source_label || "External Chat"
		: space?.name || conv.agent_name || "General Chat";
	const returnsAt =
		snoozed && work?.deferUntil ? new Date(work.deferUntil) : null;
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
					if (typeof sourceId === "string")
						drag.onDrop(sourceId, conv.id);
				},
			}),
		);
	}, [conv.id, drag]);

	async function copyChatLink() {
		try {
			await navigator.clipboard.writeText(
				new URL(`/chat/${conv.id}`, location.origin).href,
			);
			toast.success("Chat link copied.");
		} catch {
			toast.error("Could not copy chat link.");
		}
	}

	function actions(
		Item: typeof DropdownMenuItem | typeof ContextMenuItem,
		Separator: typeof DropdownMenuSeparator | typeof ContextMenuSeparator,
		Sub: typeof DropdownMenuSub | typeof ContextMenuSub,
		SubTrigger:
			typeof DropdownMenuSubTrigger | typeof ContextMenuSubTrigger,
		SubContent:
			typeof DropdownMenuSubContent | typeof ContextMenuSubContent,
	) {
		return (
			<>
				{work && (
					<>
						<Item onSelect={work.onToggleNextUp}>
							<Pin />{" "}
							{work.nextUp
								? "Remove from Next Up"
								: "Add to Next Up"}
						</Item>
						{snoozed ? (
							<Item onSelect={work.onClearSnooze}>
								<Clock /> Unsnooze Chat
							</Item>
						) : (
							<Item onSelect={work.onOpenSnooze}>
								<Clock /> Snooze…
							</Item>
						)}
						<Item onSelect={work.onSetLabel}>
							<Tag /> Set Label
						</Item>
						{work.onMoveEarlier && (
							<Item onSelect={work.onMoveEarlier}>
								<ArrowUp /> Move Earlier
							</Item>
						)}
						{work.onMoveLater && (
							<Item onSelect={work.onMoveLater}>
								<ArrowDown /> Move Later
							</Item>
						)}
					</>
				)}
				{work && (
					<>
						<Separator />
						<Sub>
							<SubTrigger>
								<FolderInput /> <span>Move to Space</span>
							</SubTrigger>
							<SubContent collisionPadding={8} className="max-w-[min(18rem,calc(100vw-1rem))]">
								<ChatSpaceDestinations
									conversationId={conv.id}
									spaceId={conv.space_id}
									item={Item}
								/>
							</SubContent>
						</Sub>
					</>
				)}
				<Item onSelect={() => void copyChatLink()}>
					<Copy /> Copy Chat Link
				</Item>
				{!conv.read_only && (
					<>
						<Separator />
						<Item variant="destructive" onSelect={() => onDelete(conv)}>
							<Trash2 /> Delete Chat
						</Item>
					</>
				)}
			</>
		);
	}

	return (
		<ContextMenu>
			<ContextMenuTrigger asChild>
				<div
					ref={rowRef}
					onKeyDown={(event) => {
						if (
							event.key !== "ContextMenu" &&
							!(event.shiftKey && event.key === "F10")
						) {
							return;
						}
						event.preventDefault();
						const rect =
							event.currentTarget.getBoundingClientRect();
						event.currentTarget.dispatchEvent(
							new MouseEvent("contextmenu", {
								bubbles: true,
								clientX: rect.left,
								clientY: rect.bottom,
							}),
						);
					}}
					className={cn(
						"group relative flex items-start rounded-[var(--bf-radius-control)] transition-colors motion-reduce:transition-none hover:bg-accent",
						active && "bg-primary/10 hover:bg-primary/10 before:pointer-events-none before:absolute before:inset-y-1 before:left-0 before:w-px before:bg-primary",
					)}
				>
					<button
						type="button"
						aria-current={active ? "page" : undefined}
						aria-label={`Open ${title}`}
						aria-description={[
							context,
							conv.read_only && "Read Only",
							work?.label,
							returnsAt &&
								`Returns ${returnsAt.toLocaleString()}`,
						]
							.filter(Boolean)
							.join(" · ")}
						className="flex min-h-8 min-w-0 flex-1 items-start gap-2 rounded-[var(--bf-radius-control)] px-2 py-1.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring [@media(pointer:coarse)]:min-h-11"
						onClick={() => onSelect(conv)}
					>
						<div className="flex-1 min-w-0">
							<div className="flex min-w-0 items-center gap-2">
								<span className="min-w-0 flex-1 truncate text-sm font-medium">
									{title}
								</span>
							</div>
							<div className="flex min-w-0 items-center gap-1.5 text-xs leading-5 text-muted-foreground">
								{conv.read_only ? (
									<ChatSource source={conv} />
								) : (
									<>
										{space ? (
											<ChatSpaceMark appearance={space.appearance} className="size-3" />
										) : conv.agent_name ? (
											<Bot aria-hidden="true" className="size-3.5 shrink-0 text-power" />
										) : (
											<MessageSquare aria-hidden="true" className="size-3 shrink-0" />
										)}
										<span className="min-w-0 truncate">{context}</span>
									</>
								)}
								{work?.label && (
									<>
										<span aria-hidden="true">·</span>
										<span
											title={work.label}
											className="max-w-[50%] truncate font-medium text-foreground"
										>
											{work.label}
										</span>
									</>
								)}
								<span
									className={cn(
										"ml-auto shrink-0 text-right tabular-nums text-muted-foreground/85 transition-opacity motion-reduce:transition-none fine-hover:group-hover:opacity-0 fine-hover:group-focus-within:opacity-0",
										drag ? "fine-hover:min-w-20" : "fine-hover:min-w-12",
									)}
								>
									{returnsAt ? (
										<time
											dateTime={returnsAt.toISOString()}
											title={`Returns ${returnsAt.toLocaleString()}`}
										>
											<span className="sr-only">
												Returns{" "}
											</span>
											{returnsAt.toLocaleString([], {
												month: "short",
												day: "numeric",
												hour: "numeric",
												minute: "2-digit",
											})}
										</time>
									) : (
										<time dateTime={conv.updated_at}>
											{formatTime(conv.updated_at)}
										</time>
									)}
								</span>
							</div>
						</div>
					</button>
					<DropdownMenu>
						<DropdownMenuTrigger asChild>
							<Button
								variant="ghost"
								size="icon-sm"
								className="size-7 shrink-0 [@media(pointer:coarse)]:size-11 fine-hover:absolute fine-hover:right-0 fine-hover:bottom-0 fine-hover:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100"
								aria-label={`Chat actions for ${title}`}
							>
								<MoreVertical className="h-4 w-4" />
							</Button>
						</DropdownMenuTrigger>
						<DropdownMenuContent align="end">
							{actions(
								DropdownMenuItem,
								DropdownMenuSeparator,
								DropdownMenuSub,
								DropdownMenuSubTrigger,
								DropdownMenuSubContent,
							)}
						</DropdownMenuContent>
					</DropdownMenu>
					{work && (
						<Button
							type="button"
							variant="ghost"
							size="icon-sm"
							aria-label={`${snoozed ? "Unsnooze" : "Snooze"} ${title}`}
							title={snoozed ? "Unsnooze Chat" : "Snooze Chat"}
							onClick={
								snoozed ? work.onClearSnooze : work.onOpenSnooze
							}
							className={cn(
								"absolute bottom-0 hidden size-7 fine-hover:inline-flex fine-hover:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100",
								drag ? "right-14" : "right-7",
							)}
						>
							<Clock className="size-3.5" />
						</Button>
					)}
					{drag && (
						<Button
							ref={dragHandleRef}
							type="button"
							variant="ghost"
							size="icon-sm"
							aria-label={`Reorder ${title}`}
							title="Drag to reorder. Use arrow keys to move."
							onKeyDown={(event) => {
								if (
									event.key === "ArrowUp" &&
									work?.onMoveEarlier
								) {
									event.preventDefault();
									work.onMoveEarlier();
								}
								if (
									event.key === "ArrowDown" &&
									work?.onMoveLater
								) {
									event.preventDefault();
									work.onMoveLater();
								}
							}}
							className="absolute right-7 bottom-0 hidden size-7 cursor-grab active:cursor-grabbing fine-hover:inline-flex fine-hover:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100"
						>
							<GripVertical className="size-3.5" />
						</Button>
					)}
				</div>
			</ContextMenuTrigger>
			<ContextMenuContent>
				{actions(
					ContextMenuItem,
					ContextMenuSeparator,
					ContextMenuSub,
					ContextMenuSubTrigger,
					ContextMenuSubContent,
				)}
			</ContextMenuContent>
		</ContextMenu>
	);
}
