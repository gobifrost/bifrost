import { beforeEach, describe, expect, it } from "vitest";
import type { ChatStreamEnvelope } from "@/lib/chat-runtime";
import { useChatStore } from "./chatStore";

describe("chatStore conversation selection", () => {
	beforeEach(() => {
		useChatStore.setState(useChatStore.getInitialState());
	});

	it("keeps an active run streaming when route state reselects the same conversation", () => {
		const store = useChatStore.getState();
		store.setActiveConversation("conversation-1");
		useChatStore.setState({ isStreaming: true });

		useChatStore.getState().setActiveConversation("conversation-1");

		expect(useChatStore.getState().isStreaming).toBe(true);
	});

	it("keeps a new conversation streaming when its route becomes active", () => {
		useChatStore.setState({ isStreaming: true });

		useChatStore.getState().setActiveConversation("conversation-1");

		expect(useChatStore.getState().isStreaming).toBe(true);
	});

	it("clears streaming state when the user switches conversations", () => {
		const store = useChatStore.getState();
		store.setActiveConversation("conversation-1");
		useChatStore.setState({ isStreaming: true });

		useChatStore.getState().setActiveConversation("conversation-2");

		expect(useChatStore.getState().isStreaming).toBe(false);
	});
});

describe("chatStore run events", () => {
	const conversationId = "conversation-1";
	const envelope = (
		sequence: number,
		chunk: ChatStreamEnvelope["chunk"],
	): ChatStreamEnvelope => ({
		protocol_version: 1,
		event_id: `event-${sequence}`,
		sequence,
		conversation_id: conversationId,
		run_id: "run-1",
		occurred_at: "2026-09-02T00:00:00Z",
		chunk,
	});
	const events = [
		envelope(1, {
			type: "message_start",
			user_message_id: "user-1",
			assistant_message_id: "assistant-1",
		}),
		envelope(2, { type: "delta", content: "Hel" }),
		envelope(3, { type: "delta", content: "lo" }),
	];

	beforeEach(() => {
		useChatStore.setState(useChatStore.getInitialState());
		useChatStore.getState().stageOptimisticUserTurn(conversationId, {
			run_id: "run-1",
			user_message_id: "user-1",
			content: "Hello",
		});
	});

	it("derives the same conversation state from single, batched and replayed events", () => {
		const staged = useChatStore.getState();
		const derived = () => {
			const state = useChatStore.getState();
			return {
				projection: state.projectionsByConversation[conversationId],
				messages: state.messagesByConversation[conversationId],
				systemEvents: state.systemEventsByConversation[conversationId],
				streamingMessageId: state.streamingMessageIds[conversationId],
				isStreaming: state.isStreaming,
			};
		};

		events.forEach((event) => staged.applyChatRunEvent(conversationId, event));
		const single = derived();
		expect(single.messages).toBe(single.projection.messages);
		expect(single.messages.at(-1)).toMatchObject({ id: "assistant-1", content: "Hello" });
		expect(single).toMatchObject({
			systemEvents: [],
			streamingMessageId: "assistant-1",
			isStreaming: true,
		});

		useChatStore.setState(staged, true);
		staged.applyChatRunEvents(conversationId, events);
		expect(derived()).toEqual(single);

		useChatStore.setState(staged, true);
		staged.hydrateConversationProjection(conversationId, {}, events);
		expect(derived()).toEqual(single);
	});

	it("clears streaming state and records the system event when a run fails", () => {
		const { applyChatRunEvents } = useChatStore.getState();
		applyChatRunEvents(conversationId, events);
		applyChatRunEvents(conversationId, [
			envelope(4, { type: "error", error: "Model unavailable" }),
		]);

		const state = useChatStore.getState();
		expect(state.isStreaming).toBe(false);
		expect(state.streamingMessageIds[conversationId]).toBeNull();
		expect(state.systemEventsByConversation[conversationId]).toEqual([
			expect.objectContaining({ id: "event-4", type: "error" }),
		]);
	});

	it("does not add a message that the loaded history already contains", () => {
		const { setMessages, addMessage } = useChatStore.getState();
		const message = {
			id: "message-1",
			conversation_id: conversationId,
			role: "user" as const,
			content: "Hello",
			sequence: 1,
			created_at: "2026-09-02T00:00:00Z",
		};
		setMessages(conversationId, [message, message]);
		addMessage(conversationId, message);
		addMessage(conversationId, { ...message, id: "message-2" });
		addMessage(conversationId, { ...message, id: "message-2" });

		expect(
			useChatStore.getState().messagesByConversation[conversationId].map(({ id }) => id),
		).toEqual(["message-1", "message-2"]);
	});
});
