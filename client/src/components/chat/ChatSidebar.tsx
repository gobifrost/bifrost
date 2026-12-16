/** Navigation for ordinary Chat conversations and artifacts. */

import { useId, useState, type ReactNode } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import {
	CalendarClock,
	Check,
	ChevronRight,
	Files,
	PanelLeftClose,
	Plus,
	Search,
} from "lucide-react";

import { ChatSource } from "./ChatSource";
import { Button } from "@/components/ui/button";
import {
	Command,
	CommandEmpty,
	CommandInput,
	CommandItem,
	CommandList,
} from "@/components/ui/command";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import {
	AlertDialog,
	AlertDialogAction,
	AlertDialogCancel,
	AlertDialogContent,
	AlertDialogDescription,
	AlertDialogFooter,
	AlertDialogHeader,
	AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { cn } from "@/lib/utils";
import { useChatStore } from "@/stores/chatStore";
import { useConversations, useDeleteConversation } from "@/hooks/useChat";
import type { ConversationSummary } from "@/hooks/useChat";
import { ConversationRecord } from "./ConversationRecord";
import { ChatSnoozeDialog } from "./ChatSnoozeDialog";
import { useChatSidebarSections } from "./useChatSidebarSections";
import {
	useChatSpaceSelection,
	useChatSpaces,
	useChatWorkPreferences,
	useSnoozedChats,
} from "./useChatSpaces";

interface ChatSidebarProps {
	className?: string;
	onClose?: () => void;
	onConversationSelected?: () => void;
	spaces?: (onNewChat: () => void) => ReactNode;
}

const sidebarSectionHeadingClasses =
	"flex min-h-8 w-full items-center gap-1.5 rounded px-2 text-left text-xs font-semibold text-muted-foreground outline-none hover:bg-muted/60 focus-visible:ring-2 focus-visible:ring-ring [@media(pointer:coarse)]:min-h-11";

function conversationMatches(
	conversation: ConversationSummary,
	searchTerm: string,
	personalLabel?: string | null,
	spaceName?: string,
) {
	const term = searchTerm.trim().toLowerCase();
	if (!term) return true;
	return [
		conversation.title,
		conversation.agent_name,
		conversation.source_label,
		conversation.last_message_preview,
		personalLabel,
		spaceName,
	].some((value) => value?.toLowerCase().includes(term));
}

function belongsToSelectedSpace(
	conversation: ConversationSummary,
	selectedSpaceId: string | null,
) {
	if (!selectedSpaceId) return true;
	return conversation.space_id === selectedSpaceId;
}

export function ChatSidebar({
	className,
	onClose,
	onConversationSelected,
	spaces: spaceNavigation,
}: ChatSidebarProps) {
	const navigate = useNavigate();
	const location = useLocation();
	const recentsHeadingId = useId();
	const pinnedHeadingId = useId();
	const snoozedHeadingId = useId();
	const [deleteError, setDeleteError] = useState<string | null>(null);
	const [deleteTarget, setDeleteTarget] =
		useState<ConversationSummary | null>(null);
	const [searchOpen, setSearchOpen] = useState(false);
	const [searchTerm, setSearchTerm] = useState("");
	const [labelTarget, setLabelTarget] = useState<ConversationSummary | null>(
		null,
	);
	const [label, setLabel] = useState("");
	const [snoozeTarget, setSnoozeTarget] =
		useState<ConversationSummary | null>(null);
	const [preferenceError, setPreferenceError] = useState<string | null>(null);
	const [pinnedOpen, setPinnedOpen] = useState(true);
	const [snoozedOpen, setSnoozedOpen] = useState(true);
	const { recentsOpen, toggleRecents } = useChatSidebarSections();
	const { selectedSpaceId, selectedSpace } = useChatSpaceSelection();
	const { spaces } = useChatSpaces();
	const spaceById = new Map(
		spaces.map((space) => [space.id, space]),
	);
	const {
		preferences,
		order,
		isSaving: savingPreferences,
		isLoading: loadingPreferences,
		updatePreference,
		moveNextUp,
	} = useChatWorkPreferences();
	const preferenceIds = Object.keys(preferences);
	const snoozedIds = useSnoozedChats(preferences);

	const { activeConversationId, setActiveConversation, setActiveAgent } =
		useChatStore();
	const {
		data: conversations,
		isLoading: isLoadingConversations,
		isError: conversationsError,
		isFetching: fetchingConversations,
		refetch: refetchConversations,
	} = useConversations({
		includeIds: preferenceIds,
		spaceId: selectedSpaceId,
	});
	const deleteConversation = useDeleteConversation();

	const recentConversations = conversations?.filter((conversation) =>
		belongsToSelectedSpace(conversation, selectedSpaceId),
	);
	const isSnoozed = (conversation: ConversationSummary) =>
		snoozedIds.has(conversation.id);
	const pinnedConversations = (recentConversations ?? [])
		.filter(
			(conversation) =>
				preferences[conversation.id]?.next_up &&
				!isSnoozed(conversation),
		)
		.sort((left, right) => {
			const leftIndex = order.indexOf(left.id);
			const rightIndex = order.indexOf(right.id);
			return (
				(leftIndex === -1 ? Number.MAX_SAFE_INTEGER : leftIndex) -
				(rightIndex === -1 ? Number.MAX_SAFE_INTEGER : rightIndex)
			);
		});
	const snoozedConversations = (recentConversations ?? []).filter(isSnoozed).sort(
		(left, right) => Date.parse(preferences[left.id].defer_until!) - Date.parse(preferences[right.id].defer_until!),
	);
	const engagedConversationIds = new Set([
		...pinnedConversations.map(({ id }) => id),
		...snoozedConversations.map(({ id }) => id),
	]);
	const recents = recentConversations?.filter(
		({ id }) => !engagedConversationIds.has(id),
	);
	const searchResults = recentConversations?.filter((conversation) =>
		conversationMatches(
			conversation, searchTerm, preferences[conversation.id]?.label,
			conversation.space_id ? spaceById.get(conversation.space_id)?.name : undefined,
		),
	);
	const recentsLabel = selectedSpace
		? `Recents in ${selectedSpace.name}`
		: "Recents";

	const handleNewChat = () => {
		setActiveConversation(null);
		setActiveAgent(null);
		navigate("/chat");
		onConversationSelected?.();
	};

	const handleSelectConversation = (conversation: ConversationSummary) => {
		setSearchOpen(false);
		setSearchTerm("");
		setActiveConversation(conversation.id);
		setActiveAgent(conversation.agent_id ?? null);
		navigate(`/chat/${conversation.id}`);
		onConversationSelected?.();
	};

	const handleDeleteConfirm = () => {
		if (!deleteTarget || deleteConversation.isPending) return;
		const wasActive = activeConversationId === deleteTarget.id;
		setDeleteError(null);
		deleteConversation.mutate(
			{ params: { path: { conversation_id: deleteTarget.id } } },
			{
				onSuccess: () => {
					setDeleteTarget(null);
					if (wasActive) navigate("/chat");
				},
				onError: () =>
					setDeleteError(
						"Could not delete this conversation. Try again.",
					),
			},
		);
	};

	const openLabelEditor = (conversation: ConversationSummary) => {
		setLabel("");
		setPreferenceError(null);
		setLabelTarget(conversation);
	};

	const savePreference = async (save: () => Promise<unknown>) => {
		setPreferenceError(null);
		try {
			await save();
			return true;
		} catch {
			setPreferenceError("Could not save chat organization. Try again.");
			return false;
		}
	};

	const query = label.trim().toLowerCase();
	const currentLabel = labelTarget && preferences[labelTarget.id]?.label;
	const savedLabels = [...new Set(
		Object.values(preferences).flatMap((mark) => mark.label ? [mark.label] : []),
	)].sort();
	const matchingLabels = savedLabels.filter((value) => value.toLowerCase().includes(query));
	const canCreateLabel = query.length > 0 &&
		!matchingLabels.some((value) => value.toLowerCase() === query);
	const saveLabel = async (value: string | null) => {
		if (!labelTarget) return;
		if (
			await savePreference(() =>
				updatePreference(labelTarget.id, { label: value }),
			)
		) {
			setLabelTarget(null);
		}
	};

	const moveRelative = async (
		conversationId: string,
		adjacentId: string,
		position: "before" | "after",
	) => {
		const sourceIndex = order.indexOf(conversationId);
		const adjacentIndex = order.indexOf(adjacentId);
		if (sourceIndex < 0 || adjacentIndex < 0) return;
		const targetIndex =
			position === "before"
				? adjacentIndex - (sourceIndex < adjacentIndex ? 1 : 0)
				: adjacentIndex + (sourceIndex < adjacentIndex ? 0 : 1);
		await savePreference(() => moveNextUp(conversationId, targetIndex));
	};

	const workControls = (
		conversation: ConversationSummary,
		index?: number,
	) => {
		const preference = preferences[conversation.id];
		return {
			nextUp: preference?.next_up ?? false,
			snoozed: snoozedIds.has(conversation.id),
			deferUntil: preference?.defer_until,
			label: preference?.label,
			onToggleNextUp: () =>
				void savePreference(() =>
					updatePreference(conversation.id, {
						next_up: !(preference?.next_up ?? false),
					}),
				),
			onOpenSnooze: () => setSnoozeTarget(conversation),
			onClearSnooze: () =>
				void savePreference(() =>
					updatePreference(conversation.id, { defer_until: null }),
				),
			onSetLabel: () => openLabelEditor(conversation),
			onMoveEarlier:
				index !== undefined && index > 0
					? () =>
							void moveRelative(
								conversation.id,
								pinnedConversations[index - 1].id,
								"before",
							)
					: undefined,
			onMoveLater:
				index !== undefined && index < pinnedConversations.length - 1
					? () =>
							void moveRelative(
								conversation.id,
								pinnedConversations[index + 1].id,
								"after",
							)
					: undefined,
		};
	};

	const renderConversation = (
		conversation: ConversationSummary,
		index?: number,
	) => (
		<li key={conversation.id}>
			<ConversationRecord
				conversation={conversation}
				active={activeConversationId === conversation.id}
				onSelect={handleSelectConversation}
				onDelete={(target) => {
					setDeleteError(null);
					setDeleteTarget(target);
				}}
				work={workControls(conversation, index)}
				space={
					conversation.space_id
						? spaceById.get(conversation.space_id)
						: undefined
				}
				drag={
					index === undefined
						? undefined
						: {
							onDrop: (sourceId, targetId) => {
								const targetIndex = order.indexOf(targetId);
								if (targetIndex < 0) return;
								void savePreference(() =>
									moveNextUp(sourceId, targetIndex),
								);
							},
						}
				}
			/>
		</li>
	);

	return (
		<div
			className={cn(
				"flex h-full min-h-0 flex-col bg-background",
				className,
			)}
		>
			<div className="space-y-1 border-b px-3 py-2">
				<div className="flex min-h-8 items-center gap-1">
					{onClose && (
						<Button
							variant="ghost"
							size="icon-sm"
							className="size-8 [@media(pointer:coarse)]:size-11"
							onClick={onClose}
							aria-label="Close chat sidebar"
						>
							<PanelLeftClose className="size-4" />
						</Button>
					)}
					<h2 className="font-display text-sm font-semibold">Chat</h2>
				</div>
				<nav aria-label="Chat tools" className="grid gap-0.5">
					<Button
						variant="ghost"
						size="sm"
						className="justify-start [@media(pointer:coarse)]:h-11"
						onClick={handleNewChat}
					>
						<Plus className="size-4" /> New Chat
					</Button>
					<Button
						variant="ghost"
						size="sm"
						className="justify-start [@media(pointer:coarse)]:h-11"
						onClick={() => setSearchOpen(true)}
					>
						<Search className="size-4" /> Search Chats
					</Button>
					{[
						{ path: "/chat/artifacts", label: "Artifacts", Icon: Files },
						{ path: "/chat/routines", label: "Routines", Icon: CalendarClock },
					].map(({ path, label, Icon }) => (
						<Button
							key={path}
							variant={location.pathname === path ? "secondary" : "ghost"}
							aria-current={location.pathname === path ? "page" : undefined}
							size="sm"
							className="justify-start [@media(pointer:coarse)]:h-11"
							onClick={() => {
								navigate(path);
								onConversationSelected?.();
							}}
						>
							<Icon className="size-4" /> {label}
						</Button>
					))}
				</nav>
				{spaceNavigation?.(handleNewChat)}
			</div>

			<div className="min-h-0 flex-1 overflow-y-auto px-2 py-2">
				{preferenceError && !labelTarget && (
					<div
						role="alert"
						className="mb-2 flex items-center justify-between gap-2 px-1 text-sm text-destructive"
					>
						<span>{preferenceError}</span>
						<Button
							type="button"
							variant="ghost"
							size="sm"
							onClick={() => setPreferenceError(null)}
						>
							Dismiss
						</Button>
					</div>
				)}
				{pinnedConversations.length > 0 && (
					<section
						aria-labelledby={pinnedHeadingId}
						className="mb-2 px-1"
					>
						<button
							id={pinnedHeadingId}
							type="button"
							aria-expanded={pinnedOpen}
							aria-controls={`${pinnedHeadingId}-content`}
							onClick={() => setPinnedOpen((open) => !open)}
							className={sidebarSectionHeadingClasses}
						>
							<ChevronRight
								aria-hidden="true"
								className={cn(
									"size-4 shrink-0 text-muted-foreground transition-transform motion-reduce:transition-none",
									pinnedOpen && "rotate-90",
								)}
							/>
							<span className="min-w-0 flex-1 truncate">
								Next Up
							</span>
							<span
								aria-hidden="true"
								className="min-w-7 rounded-full bg-primary/10 px-1.5 py-0.5 text-right text-xs font-medium tabular-nums text-primary"
							>
								{pinnedConversations.length}
							</span>
						</button>
						{pinnedOpen && (
							<ul
								id={`${pinnedHeadingId}-content`}
								className="space-y-1 pt-1"
							>
								{pinnedConversations.map(
									(conversation, index) =>
										renderConversation(conversation, index),
								)}
							</ul>
						)}
					</section>
				)}
				{snoozedConversations.length > 0 && (
					<section
						aria-labelledby={snoozedHeadingId}
						className="mb-2 px-1"
					>
						<button
							id={snoozedHeadingId}
							type="button"
							aria-expanded={snoozedOpen}
							aria-controls={`${snoozedHeadingId}-content`}
							onClick={() => setSnoozedOpen((open) => !open)}
							className={sidebarSectionHeadingClasses}
						>
							<ChevronRight
								aria-hidden="true"
								className={cn(
									"size-4 shrink-0 text-muted-foreground transition-transform motion-reduce:transition-none",
									snoozedOpen && "rotate-90",
								)}
							/>
							<span className="min-w-0 flex-1 truncate">
								Snoozed
							</span>
							<span
								aria-hidden="true"
								className="min-w-7 rounded-full bg-muted px-1.5 py-0.5 text-right text-xs font-medium tabular-nums text-muted-foreground"
							>
								{snoozedConversations.length}
							</span>
						</button>
						{snoozedOpen && (
							<ul
								id={`${snoozedHeadingId}-content`}
								className="space-y-1 pt-1"
							>
								{snoozedConversations.map((conversation) =>
									renderConversation(conversation),
								)}
							</ul>
						)}
					</section>
				)}
				<section aria-labelledby={recentsHeadingId} className="px-1">
					<button
						id={recentsHeadingId}
						type="button"
						aria-expanded={recentsOpen}
						aria-controls={`${recentsHeadingId}-content`}
						onClick={toggleRecents}
						className={sidebarSectionHeadingClasses}
					>
						<ChevronRight
							aria-hidden="true"
							className={cn(
								"size-4 shrink-0 text-muted-foreground transition-transform motion-reduce:transition-none",
								recentsOpen && "rotate-90",
							)}
						/>
						<span className="min-w-0 flex-1 truncate">
							{recentsLabel}
						</span>
						<span
							aria-hidden="true"
							className="min-w-7 rounded-full bg-muted px-1.5 py-0.5 text-right text-xs font-medium tabular-nums text-muted-foreground"
						>
							{recents?.length ?? 0}
						</span>
					</button>

					{recentsOpen && (
						<div
							id={`${recentsHeadingId}-content`}
							className="pt-1"
						>
							{conversationsError && (
								<div
									role="alert"
									className="mb-3 space-y-3 rounded-[var(--bf-radius-control)] border border-[var(--bf-warning)]/20 bg-[var(--bf-warning-soft)] p-4 text-sm"
								>
									<p>
										{conversations
											? "Could not refresh conversations. Previously loaded conversations are still shown."
											: "Conversations could not be loaded."}
									</p>
									<Button
										type="button"
										variant="outline"
										className="min-h-11"
										disabled={fetchingConversations}
										onClick={() =>
											void refetchConversations()
										}
									>
										{fetchingConversations
											? "Retrying…"
											: "Retry conversations"}
									</Button>
								</div>
							)}
							{isLoadingConversations || loadingPreferences ? (
								<div
									role="status"
									aria-label="Loading conversations"
									className="space-y-2"
								>
									{[1, 2, 3].map((item) => (
										<Skeleton
											key={item}
											className="h-12 w-full"
										/>
									))}
								</div>
							) : conversationsError &&
							  !conversations ? null : recents?.length ? (
								<ul className="space-y-1">
									{recents.map((conversation) =>
										renderConversation(conversation),
									)}
								</ul>
							) : (
								<p className="py-2 text-sm text-muted-foreground">
									{selectedSpace
										? `No recent chats in ${selectedSpace.name}.`
										: "No conversations yet"}
								</p>
							)}
						</div>
					)}
				</section>
			</div>

			<Dialog
				open={searchOpen}
				onOpenChange={(open) => {
					setSearchOpen(open);
					if (!open) setSearchTerm("");
				}}
			>
				<DialogContent className="max-w-lg gap-0 overflow-hidden p-0">
					<DialogTitle className="sr-only">Search Chats</DialogTitle>
					<DialogDescription className="sr-only">
						Find a conversation by title, space, label, agent, source, or message preview.
					</DialogDescription>
					<Command shouldFilter={false} label="Search Chats">
						<CommandInput
							placeholder="Search chats…"
							value={searchTerm}
							onValueChange={setSearchTerm}
						/>
						<CommandList>
							<CommandEmpty>
								{searchTerm.trim()
									? "No matching chats."
									: "No chats yet."}
							</CommandEmpty>
							{searchResults?.map((conversation) => (
								<CommandItem
									key={conversation.id}
									value={conversation.id}
									onSelect={() =>
										handleSelectConversation(conversation)
									}
								>
									<span className="min-w-0 flex-1 truncate">
										{conversation.title ||
											conversation.agent_name ||
											"Untitled"}
									</span>
									{preferences[conversation.id]?.label && (
										<span className="max-w-28 truncate text-xs text-muted-foreground">
											{preferences[conversation.id].label}
										</span>
									)}
									{conversation.source_label && (
										<ChatSource source={conversation} />
									)}
									{conversation.agent_name &&
										conversation.title && (
											<span className="max-w-28 truncate text-xs text-muted-foreground">
												{conversation.agent_name}
											</span>
										)}
								</CommandItem>
							))}
						</CommandList>
					</Command>
				</DialogContent>
			</Dialog>

			<ChatSnoozeDialog
				open={Boolean(snoozeTarget)}
				onOpenChange={(open) => {
					if (!open) setSnoozeTarget(null);
				}}
				onSnooze={async (until) => {
					if (!snoozeTarget) return;
					setPreferenceError(null);
					try {
						await updatePreference(snoozeTarget.id, {
							defer_until: until,
						});
					} catch {
						setPreferenceError(
							"Could not save chat organization. Try again.",
						);
						throw new Error("Could not snooze chat");
					}
				}}
			/>

			<Dialog
				open={Boolean(labelTarget)}
				onOpenChange={(open) => !open && setLabelTarget(null)}
			>
				<DialogContent className="max-w-sm">
					<DialogTitle>Set Chat Label</DialogTitle>
					<DialogDescription>
						Choose a personal label for{" "}
						{labelTarget?.title ||
							labelTarget?.agent_name ||
							"this chat"}
						.
					</DialogDescription>
					<Command shouldFilter={false} label="Find or Create a Label">
						<CommandInput
							placeholder="Find or create a label…"
							maxLength={80}
							value={label}
							onValueChange={setLabel}
							disabled={savingPreferences}
						/>
						<CommandList>
							<CommandEmpty>Type a name to create a label.</CommandEmpty>
							{matchingLabels.map((value) => (
								<CommandItem
									key={value}
									value={`label:${value}`}
									disabled={savingPreferences}
									onSelect={() => void saveLabel(value)}
								>
									<span className="break-all">{value}</span>
									{currentLabel === value && <Check className="ml-auto size-4" aria-label="Current label" />}
								</CommandItem>
							))}
							{canCreateLabel && (
								<CommandItem value="create" disabled={savingPreferences} onSelect={() => void saveLabel(label.trim())}>
									<span className="break-all">Create “{label.trim()}”</span>
								</CommandItem>
							)}
							{currentLabel && !query && (
								<CommandItem value="remove" disabled={savingPreferences} onSelect={() => void saveLabel(null)}>
									Remove Label
								</CommandItem>
							)}
						</CommandList>
					</Command>
					{preferenceError && <p role="alert" className="text-sm text-destructive">{preferenceError}</p>}
				</DialogContent>
			</Dialog>

			<AlertDialog
				open={Boolean(deleteTarget)}
				onOpenChange={(open) => {
					if (!open && !deleteConversation.isPending)
						setDeleteTarget(null);
				}}
			>
				<AlertDialogContent>
					<AlertDialogHeader>
						<AlertDialogTitle>
							Delete Conversation?
						</AlertDialogTitle>
						<AlertDialogDescription className="[overflow-wrap:anywhere]">
							This will delete the conversation “
							{deleteTarget?.title ||
								deleteTarget?.agent_name ||
								"Untitled"}
							”. This action cannot be undone.
						</AlertDialogDescription>
					</AlertDialogHeader>
					{deleteError && (
						<p role="alert" className="text-sm text-destructive">
							{deleteError}
						</p>
					)}
					<AlertDialogFooter>
						<AlertDialogCancel
							disabled={deleteConversation.isPending}
						>
							Cancel
						</AlertDialogCancel>
						<AlertDialogAction
							disabled={deleteConversation.isPending}
							onClick={(event) => {
								event.preventDefault();
								handleDeleteConfirm();
							}}
							className="min-h-11 bg-destructive text-destructive-foreground hover:bg-destructive/90"
						>
							{deleteConversation.isPending
								? "Deleting…"
								: "Delete"}
						</AlertDialogAction>
					</AlertDialogFooter>
				</AlertDialogContent>
			</AlertDialog>
		</div>
	);
}
