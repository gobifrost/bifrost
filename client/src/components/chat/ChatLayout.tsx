/**
 * ChatLayout Component
 *
 * Main container for the chat UI.
 * Provides a responsive layout with sidebar and chat window.
 */

import { ChatSource } from "./ChatSource";
import { useState, useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { RoutinesLibrary } from "./RoutinesLibrary";
import { PanelLeft } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ChatSidebar } from "./ChatSidebar";
import { ChatWindow } from "./ChatWindow";
import { ArtifactsLibrary } from "./ArtifactsLibrary";
import { ChatConversationSpaceMenu } from "./ChatConversationSpaceMenu";
import { ChatSpacesNav } from "./ChatSpacesNav";
import { ChatStartWorkList } from "./ChatStartWorkList";
import {
	ChatSidebarResizeHandle,
	useChatSidebarWidth,
} from "./ChatSidebarResizeHandle";
import { useChatSpaceSelection } from "./useChatSpaces";
import { useChatStore } from "@/stores/chatStore";
import { useChatPresentation } from "@/hooks/useChatPresentation";
import { useConversation } from "@/hooks/useChat";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { Header } from "@/components/layout/Header";
import { useWorkspaceNavigation } from "@/contexts/WorkspaceNavigationContext";

interface ChatLayoutProps {
	initialConversationId?: string;
	view?: "chat" | "artifacts" | "routines";
}

export function ChatLayout({
	initialConversationId,
	view = "chat",
}: ChatLayoutProps) {
	const navigate = useNavigate();
	const sidebarTriggerRef = useRef<HTMLButtonElement>(null);
	const isDesktop = useMediaQuery("(min-width: 900px)");
	const workspaceNavigation = useWorkspaceNavigation();
	const { selectedSpaceId, selectedSpace } = useChatSpaceSelection();
	const [sidebarState, setSidebarState] = useState<
		"auto" | "open" | "closed"
	>("auto");
	const { width: sidebarWidth, updateWidth: updateSidebarWidth } =
		useChatSidebarWidth();
	const isSidebarOpen =
		sidebarState === "auto" ? isDesktop : sidebarState === "open";

	// Get active conversation from store
	const activeConversationId = useChatStore(
		(state) => state.activeConversationId,
	);
	const setActiveConversation = useChatStore(
		(state) => state.setActiveConversation,
	);

	// Set initial conversation if provided (in effect, not during render)
	useEffect(() => {
		if (initialConversationId && activeConversationId !== initialConversationId) {
			setActiveConversation(initialConversationId);
		}
	}, [initialConversationId, activeConversationId, setActiveConversation]);

	// Get conversation details for header
	const { data: conversation, isLoading: loadingConversation } = useConversation(
		activeConversationId ?? undefined,
	);
	useChatPresentation(view === "chat" && conversation?.needs_presentation ? conversation.id : undefined);
	const readOnly = Boolean(conversation?.read_only);
	const awaitingAccess = Boolean(
		(initialConversationId && initialConversationId !== activeConversationId) ||
		loadingConversation,
	);
	const showChatNavigationTrigger = !isSidebarOpen || !isDesktop;
	const chatTitle =
		view === "routines" ? "Routines" : view === "artifacts"
			? "Artifacts"
			: conversation?.title || conversation?.agent_name || "Chat";
	const leading = (
		<>
			{showChatNavigationTrigger && (
				<Button
					variant="ghost"
					size="icon-sm"
					className="-ml-1 size-11 sm:ml-0"
					ref={sidebarTriggerRef}
					aria-label="Open chat sidebar"
					onClick={() => setSidebarState("open")}
				>
					<PanelLeft className="h-4 w-4" />
				</Button>
			)}
			<div className="min-w-0 flex-1 basis-40 px-1">
				<h1
					className="line-clamp-1 font-display text-sm font-medium [overflow-wrap:anywhere]"
					title={chatTitle}
				>
					{chatTitle}
				</h1>
				{view === "chat" && conversation?.read_only && (
					<ChatSource source={conversation} />
				)}
				{view === "chat" && !readOnly &&
					conversation?.agent_name &&
					conversation?.title && (
						<p
							className="line-clamp-1 text-xs text-muted-foreground [overflow-wrap:anywhere]"
							title={conversation.agent_name}
						>
							with {conversation.agent_name}
						</p>
					)}
			</div>
			{view === "chat" && activeConversationId && !awaitingAccess && !readOnly && (
				<ChatConversationSpaceMenu
					conversationId={activeConversationId}
					spaceId={conversation?.space_id}
				/>
			)}
		</>
	);

	return (
		<div className="flex h-full min-h-0 overflow-hidden bg-background">
			{isDesktop ? (
				isSidebarOpen && (
					<aside
						className="relative h-full shrink-0 border-r bg-background"
						style={{ width: sidebarWidth }}
						aria-label="Chat navigation"
					>
						<ChatSidebar
							className="w-full"
							spaces={(onNewChat) => (
								<ChatSpacesNav onNewChat={onNewChat} />
							)}
							onClose={() => setSidebarState("closed")}
						/>
						<ChatSidebarResizeHandle
							width={sidebarWidth}
							onWidthChange={updateSidebarWidth}
						/>
					</aside>
				)
			) : (
				<Sheet
					open={isSidebarOpen}
					onOpenChange={(open) =>
						setSidebarState(open ? "open" : "closed")
					}
				>
					<SheetContent
						side="left"
						showCloseButton={false}
						className="w-80 max-w-[calc(100vw-2rem)] p-0"
						aria-describedby={undefined}
						onCloseAutoFocus={(event) => {
							event.preventDefault();
							sidebarTriggerRef.current?.focus();
						}}
					>
						<SheetTitle className="sr-only">
							Chat navigation
						</SheetTitle>
						<ChatSidebar
							spaces={(onNewChat) => (
								<ChatSpacesNav onNewChat={onNewChat} />
							)}
							className="w-full"
							onClose={() => setSidebarState("closed")}
							onConversationSelected={() =>
								setSidebarState("closed")
							}
						/>
					</SheetContent>
				</Sheet>
			)}

			{/* Main Content */}
			<div className="flex-1 min-h-0 flex flex-col min-w-0 overflow-hidden">
				{workspaceNavigation ? (
					<Header
						compact
						leading={leading}
						onMobileMenuToggle={workspaceNavigation.openMobileNavigation}
					/>
				) : (
					<header className="relative z-10 flex min-h-11 shrink-0 items-center border-b bg-background px-2">
						{leading}
					</header>
				)}

				{view === "artifacts" ? (
					<ArtifactsLibrary />
				) : view === "routines" ? (
					<RoutinesLibrary onOpenChat={(id) => navigate(`/chat/${id}`)} />
				) : (
					<ChatWindow
						conversationId={activeConversationId ?? undefined}
						agentName={conversation?.agent_name}
						textOnly={conversation?.channel === "specialist"}
						readOnly={awaitingAccess || readOnly}
						newConversationSpaceId={
							activeConversationId ? undefined : selectedSpaceId ?? undefined
						}
						newConversationSpaceName={
							activeConversationId ? undefined : selectedSpace?.name
						}
						startContent={
							workspaceNavigation ? <ChatStartWorkList /> : undefined
						}
					/>
				)}
			</div>
		</div>
	);
}
