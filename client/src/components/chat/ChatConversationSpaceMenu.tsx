import { ChatSpaceMark } from "./ChatSpaceMark";
import type { ContextMenuItem } from "@/components/ui/context-menu";
import { toast } from "sonner";
import { FolderInput, Layers } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useChatSpaces } from "./useChatSpaces";

export function ChatConversationSpaceMenu({
	conversationId,
	spaceId,
}: {
	conversationId: string;
	spaceId: string | null | undefined;
}) {
	const { spaces, isLoading, isMoving } = useChatSpaces();
	const selectedSpace = spaces.find((space) => space.id === spaceId);

	return (
		<DropdownMenu>
			<DropdownMenuTrigger asChild>
				<Button
					variant="ghost"
					size="sm"
					className="max-w-40 shrink-0 [@media(pointer:coarse)]:min-h-11 [@media(pointer:coarse)]:min-w-11"
					aria-label="Move chat to space"
					disabled={isLoading || isMoving}
				>
					{selectedSpace ? (
						<ChatSpaceMark appearance={selectedSpace.appearance} />
					) : (
						<FolderInput className="size-4" aria-hidden="true" />
					)}
					<span className="hidden min-w-0 truncate sm:block">
						{selectedSpace?.name ?? "Move"}
					</span>
				</Button>
			</DropdownMenuTrigger>
			<DropdownMenuContent align="end" aria-label="Move to Space" className="max-w-[min(18rem,calc(100vw-1rem))]">
				<ChatSpaceDestinations
					conversationId={conversationId}
					spaceId={spaceId}
					item={DropdownMenuItem}
				/>
			</DropdownMenuContent>
		</DropdownMenu>
	);
}

export function ChatSpaceDestinations({
	conversationId,
	spaceId,
	item: Item,
}: {
	conversationId: string;
	spaceId: string | null | undefined;
	item: typeof DropdownMenuItem | typeof ContextMenuItem;
}) {
	const { spaces, moveConversation, isMoving } = useChatSpaces();

	async function move(destination: string | null) {
		try {
			await moveConversation({ conversationId, spaceId: destination });
		} catch {
			toast.error("Could not move this chat. Try again.");
		}
	}

	return (
		<>
			<Item
				className="[@media(pointer:coarse)]:min-h-11"
				disabled={!spaceId || isMoving}
				onSelect={() => void move(null)}
			>
				<Layers aria-hidden="true" />
				<span className="truncate">All Chats</span>
			</Item>
			{spaces.map((space) => (
				<Item
					key={space.id}
					className="[@media(pointer:coarse)]:min-h-11"
					disabled={space.id === spaceId || isMoving}
					onSelect={() => void move(space.id)}
				>
					<ChatSpaceMark appearance={space.appearance} />
					<span className="truncate" title={space.name}>{space.name}</span>
				</Item>
			))}
		</>
	);
}
