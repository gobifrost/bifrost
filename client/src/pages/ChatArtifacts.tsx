import { ChatLayout } from "@/components/chat/ChatLayout";
import { ChatSpaceSelectionBoundary } from "@/components/chat/useChatSpaces";

export function ChatArtifacts() {
	return (
		<div className="h-full">
			<ChatSpaceSelectionBoundary>
				<ChatLayout view="artifacts" />
			</ChatSpaceSelectionBoundary>
		</div>
	);
}

export default ChatArtifacts;
