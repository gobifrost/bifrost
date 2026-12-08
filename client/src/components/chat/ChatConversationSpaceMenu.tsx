import { FolderInput } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuLabel,
	DropdownMenuSeparator,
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
	const { spaces, moveConversation, isLoading, isMoving } = useChatSpaces();
	const selectedSpace = spaces.find((space) => space.id === spaceId);

	return (
		<DropdownMenu>
			<DropdownMenuTrigger asChild>
				<Button
					variant="ghost"
					size="sm"
					className="min-h-11 max-w-40 shrink-0"
					aria-label="Move chat to space"
					disabled={isLoading || isMoving}
				>
					<FolderInput className="size-4" aria-hidden="true" />
					<span className="hidden min-w-0 truncate sm:block">
						{selectedSpace?.name ?? "Move"}
					</span>
				</Button>
			</DropdownMenuTrigger>
			<DropdownMenuContent align="end">
				<DropdownMenuLabel>Move chat to space</DropdownMenuLabel>
				<DropdownMenuSeparator />
				<DropdownMenuItem
					disabled={!spaceId}
					onSelect={() =>
						moveConversation({ conversationId, spaceId: null })
					}
				>
					All chats
				</DropdownMenuItem>
				{spaces.map((space) => (
					<DropdownMenuItem
						key={space.id}
						disabled={space.id === spaceId}
						onSelect={() =>
							moveConversation({
								conversationId,
								spaceId: space.id,
							})
						}
					>
						{space.name}
					</DropdownMenuItem>
				))}
			</DropdownMenuContent>
		</DropdownMenu>
	);
}
