import { ChevronRight, ListOrdered } from "lucide-react";
import { ChatSpaceMark } from "./ChatSpaceMark";
import { Link } from "react-router-dom";
import { useConversations } from "@/hooks/useChat";
import {
	useChatSpaceSelection,
	useChatSpaces,
	useChatWorkPreferences,
	useSnoozedChats,
} from "./useChatSpaces";

/** Resume a personal priority from a blank composer, including on phones where the sidebar is closed. */
export function ChatStartWorkList() {
	const { spaces } = useChatSpaces();
	const { selectedSpaceId } = useChatSpaceSelection();
	const { order, preferences } = useChatWorkPreferences();
	const { data: chats = [] } = useConversations({ includeIds: order });
	const snoozed = useSnoozedChats(preferences);
	const byId = new Map(chats.map((chat) => [chat.id, chat]));
	const upcoming = order.flatMap((id) => {
		const chat = byId.get(id);
		const mark = preferences[id];
		if (
			!chat ||
			!mark?.next_up ||
			(selectedSpaceId && chat.space_id !== selectedSpaceId)
		)
			return [];
		if (snoozed.has(id)) return [];
		return [chat];
	});
	if (!upcoming.length) return null;

	return (
		<nav aria-label="Resume Next Up" className="mx-4 mb-3 sm:mt-4">
			<h3 className="mb-1 flex items-center gap-2 text-sm font-semibold">
				<ListOrdered
					aria-hidden="true"
					className="size-4 text-muted-foreground"
				/>
				Next Up
			</h3>
			<ol className="max-h-48 overflow-auto divide-y divide-border/60 border-y border-border/60">
				{upcoming.map((chat) => {
					const space = spaces.find(
						(entry) => entry.id === chat.space_id,
					);
					return (
						<li key={chat.id}>
							<Link
								to={`/chat/${chat.id}`}
								className="group flex min-h-10 items-center gap-2 rounded-sm py-1.5 text-sm hover:bg-muted/50 focus-visible:outline-2 focus-visible:outline-ring"
							>
								<span className="min-w-0 flex-1">
									<span className="block truncate font-medium">
										{chat.title || "Untitled Chat"}
									</span>
									{((space && !selectedSpaceId) ||
										preferences[chat.id]?.label) && (
										<span className="flex min-w-0 items-center gap-1.5 text-xs leading-5 text-muted-foreground">
											{space && !selectedSpaceId && (
												<>
													<ChatSpaceMark
														appearance={
															space.appearance
														}
														className="size-3"
													/>
													<span className="min-w-0 truncate">
														{space.name}
													</span>
												</>
											)}
											{space &&
												!selectedSpaceId &&
												preferences[chat.id]?.label && (
													<span aria-hidden="true">
														·
													</span>
												)}
											{preferences[chat.id]?.label && (
												<span className="max-w-[65%] truncate font-medium text-foreground">
													{preferences[chat.id].label}
												</span>
											)}
										</span>
									)}
								</span>
								<ChevronRight
									aria-hidden="true"
									className="mr-1 size-3.5 shrink-0 text-muted-foreground"
								/>
							</Link>
						</li>
					);
				})}
			</ol>
		</nav>
	);
}
