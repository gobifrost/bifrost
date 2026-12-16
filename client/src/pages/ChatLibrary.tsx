import { ChatLayout } from "@/components/chat/ChatLayout";
import { ChatSpaceSelectionBoundary } from "@/components/chat/useChatSpaces";

export function ChatLibrary({ view }: { view: "artifacts" | "routines" }) {
	return (
		<div className="h-full">
			<ChatSpaceSelectionBoundary>
				<ChatLayout view={view} />
			</ChatSpaceSelectionBoundary>
		</div>
	);
}

export default ChatLibrary;
