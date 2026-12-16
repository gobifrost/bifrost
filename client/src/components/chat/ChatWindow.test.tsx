/**
 * Component tests for ChatWindow.
 *
 * Covers:
 *   - No conversationId → initial empty state CTA
 *   - Empty conversation → "Start a conversation" or agent-specific greeting
 *   - Loading state renders skeleton rows
 *   - Messages from the hook render in the timeline
 *   - sendMessage gets forwarded to the ChatInput's onSend
 *
 * We stub the network + stream hooks and the store selectors so the test
 * stays deterministic.
 */

import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderWithProviders, screen, fireEvent, waitFor } from "@/test-utils";

// --- mocks --------------------------------------------------------------

const messagesRef: {
	data: Array<Record<string, unknown>> | undefined;
	isLoading: boolean;
} = { data: [], isLoading: false };

const streamRef = {
	sendMessage: vi.fn(),
	isStreaming: false,
	stopStreaming: vi.fn(),
};

const createConversationRef = {
	mutateAsync: vi.fn(),
	isPending: false,
};

const modelProfileDataRef = {
	data: {
		profiles: [
			{
				id: "profile-balanced",
				name: "Balanced",
				label: "Balanced",
				capabilities: {
					image_input: false,
					pdf_input: false,
					tool_calling: true,
					source: "verified",
					fingerprint: "test",
				},
			},
		],
		default_profile_id: "profile-balanced",
	},
};

const chatInputFilesRef: { current: File[] } = { current: [] };
const attachmentServiceRef = {
	upload: vi.fn(),
	deleteUnbound: vi.fn(),
};
const messageWindowRef = vi.fn();
const canViewAgentRuns = vi.fn(() => true);

vi.mock("@/services/chatAttachments", () => ({
	uploadChatAttachments: (...args: unknown[]) =>
		attachmentServiceRef.upload(...args),
	deleteUnboundChatAttachment: (...args: unknown[]) =>
		attachmentServiceRef.deleteUnbound(...args),
}));

vi.mock("@/hooks/useChat", () => ({
	useMessages: () => ({
		data: messagesRef.data,
		isLoading: messagesRef.isLoading,
	}),
	useCreateConversation: () => createConversationRef,
	useChatModelProfiles: () => modelProfileDataRef,
	getMessages: (...args: unknown[]) => messageWindowRef(...args),
}));

vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({ canAnywhere: canViewAgentRuns }),
}));

vi.mock("@/hooks/useChatStream", () => ({
	useChatStream: () => streamRef,
}));

// chatStore: ChatWindow uses a few selectors. Return stable defaults.
const storeSelectors = {
	setActiveConversation: vi.fn(),
	setActiveAgent: vi.fn(),
	messagesByConversation: {} as Record<string, unknown[]>,
	systemEventsByConversation: {} as Record<string, unknown[]>,
	streamingMessageIds: {} as Record<string, string | null>,
	projectionsByConversation: {} as Record<string, unknown>,
	todos: [] as unknown[],
	getToolExecution: vi.fn(() => undefined),
	setMessages: vi.fn(),
};

vi.mock("@/stores/chatStore", () => ({
	useChatStore: <T,>(selector: (s: typeof storeSelectors) => T) =>
		selector({
			...storeSelectors,
			messagesByConversation:
				messagesRef.data && messagesRef.data.length > 0
					? { "c-1": messagesRef.data }
					: storeSelectors.messagesByConversation,
		}),
	useTodos: () => storeSelectors.todos,
}));

const mockNavigate = vi.fn();
vi.mock("react-router-dom", async () => {
	const actual =
		await vi.importActual<typeof import("react-router-dom")>(
			"react-router-dom",
		);
	return { ...actual, useNavigate: () => mockNavigate };
});

// Child components we don't need to exercise — stub to simple markers.
vi.mock("./ChatMessage", () => ({
	ChatMessage: ({ message }: { message: { id: string; content?: string | null } }) => (
		<div id={`chat-message-${message.id}`} tabIndex={-1} data-marker="chat-message">
			{message.content}
		</div>
	),
}));

vi.mock("./ChatInput", () => ({
	ChatInput: ({
		onSend,
		placeholder,
		modelProfileId,
		contextUsage,
		onModelProfileChange,
	}: {
		onSend: (m: string, files: File[], profileId: string | null) => void;
		placeholder?: string;
		modelProfileId?: string | null;
		contextUsage?: { model_profile_id: string } | null;
		onModelProfileChange?: (profileId: string) => void;
	}) => (
		<div>
			<p>{`${modelProfileId ?? "none"}|${contextUsage?.model_profile_id ?? "none"}`}</p>
			<button
				type="button"
				onClick={() => onModelProfileChange?.("profile-pro")}
			>
				Choose pro
			</button>
			<input
				aria-label="chat input"
				placeholder={placeholder}
				onKeyDown={(e) => {
					if (e.key === "Enter") {
						onSend(
							(e.target as HTMLInputElement).value,
							chatInputFilesRef.current,
							modelProfileId ?? null,
						);
					}
				}}
			/>
		</div>
	),
}));

const toolCardProps = vi.hoisted(() => vi.fn());
vi.mock("./RoutineConfirmation", () => ({
	RoutineConfirmation: ({routineId}: {routineId: string}) => <div>Scheduled {routineId}</div>,
}));
vi.mock("./ToolExecutionCard", () => ({
	ToolExecutionCard: (props: Record<string, unknown>) => {
		toolCardProps(props);
		return <div data-marker="tool-card" />;
	},
}));
const needsReauthCardProps = vi.hoisted(() => vi.fn());
vi.mock("./NeedsReauthCard", async (importOriginal) => {
	const actual =
		await importOriginal<typeof import("./NeedsReauthCard")>();
	return {
		...actual,
		NeedsReauthCard: ({
			metadata,
			onConnected,
		}: {
			metadata: unknown;
			onConnected?: () => void;
		}) => {
			needsReauthCardProps({ metadata, onConnected });
			return <div data-testid="needs-reauth-card" />;
		},
	};
});
vi.mock("./ToolExecutionBadge", () => ({
	ToolExecutionBadge: () => <div data-marker="tool-badge" />,
}));
vi.mock("./ToolExecutionGroup", () => ({
	ToolExecutionGroup: ({ children }: { children: React.ReactNode }) => (
		<div data-marker="tool-group">{children}</div>
	),
}));
vi.mock("./ChatSystemEvent", () => ({
	ChatSystemEvent: () => <div data-marker="sys-event" />,
}));
vi.mock("./TodoList", () => ({
	TodoList: () => <div data-marker="todo-list" />,
}));

vi.mock("@/lib/chat-utils", () => ({
	generateMessageId: () => "test-id",
}));

import { ChatWindow } from "./ChatWindow";

beforeEach(() => {
	modelProfileDataRef.data = {
		profiles: [
			{
				id: "profile-balanced",
				name: "Balanced",
				label: "Balanced",
				capabilities: {
					image_input: false,
					pdf_input: false,
					tool_calling: true,
					source: "verified",
					fingerprint: "test",
				},
			},
		],
		default_profile_id: "profile-balanced",
	};
	messagesRef.data = [];
	messagesRef.isLoading = false;
	streamRef.sendMessage = vi.fn();
	streamRef.isStreaming = false;
	streamRef.stopStreaming = vi.fn();
	createConversationRef.mutateAsync = vi.fn();
	createConversationRef.isPending = false;
	chatInputFilesRef.current = [];
	attachmentServiceRef.upload.mockReset();
	attachmentServiceRef.deleteUnbound.mockReset();
	messageWindowRef.mockReset();
	canViewAgentRuns.mockReturnValue(true);
	storeSelectors.setActiveConversation.mockReset();
	storeSelectors.setActiveAgent.mockReset();
	storeSelectors.messagesByConversation = {};
	storeSelectors.systemEventsByConversation = {};
	storeSelectors.streamingMessageIds = {};
	storeSelectors.projectionsByConversation = {};
	storeSelectors.todos = [];
	storeSelectors.setMessages.mockReset();
	toolCardProps.mockReset();
	needsReauthCardProps.mockReset();
	mockNavigate.mockReset();
});

// --- tests --------------------------------------------------------------

describe("ChatWindow — empty states", () => {
	it.each([true, false])("expands the recorded result independently of run navigation permission: %s", (canNavigate) => {
		canViewAgentRuns.mockReturnValue(canNavigate);
		messagesRef.data = [
			{
				id: "user-1",
				role: "user",
				content: "Get the specialist's findings",
				created_at: "2026-12-08T00:00:00Z",
			},
			{
				id: "tool-1",
				role: "tool_call",
				tool_name: "delegate_to_specialist",
				created_at: "2026-12-08T00:00:01Z",
				tool_state: "completed",
				tool_result: { response: "Review complete" },
				tool_input: { task: "Inspect the ticket" },
				subagent: {
					agent_id: "agent-1",
					run_id: "child-1",
					agent_name: "Ticket Specialist",
					status: "completed",
				},
			},
			{
				id: "tool-2",
				role: "tool_call",
				tool_name: "delegate_to_specialist",
				created_at: "2026-12-08T00:00:02Z",
				tool_result: { agent_name: "Untrusted Result", run_id: "fake-child" },
			},
		];

		renderWithProviders(<ChatWindow conversationId="c-1" />);

		const row = screen.getByRole("button", { name: /ticket specialist completed/i });
		expect(row).toHaveAttribute("aria-expanded", "false");
		fireEvent.click(row);
		expect(screen.getByText("Review complete")).toBeVisible();
		expect(screen.getByText("Inspect the ticket")).toBeVisible();
		fireEvent.click(row);
		expect(screen.queryByText("Review complete")).toBeNull();
		const link = screen.queryByRole("link", { name: /open ticket specialist run in a new tab/i });
		if (canNavigate) {
			expect(link).toHaveAttribute("href", "/agents/agent-1/runs/child-1");
			expect(link).toHaveAttribute("target", "_blank");
		} else {
			expect(link).toBeNull();
			expect(screen.getByText("Ticket Specialist")).toBeInTheDocument();
		}
		expect(screen.queryByRole("link", { name: /untrusted result/i })).toBeNull();
	});

	it("restores the context model after switching conversations", async () => {
		modelProfileDataRef.data = {
			profiles: [
				...modelProfileDataRef.data.profiles,
				{
					id: "profile-pro",
					name: "Pro",
					label: "Pro",
					capabilities: {
						image_input: false,
						pdf_input: false,
						tool_calling: true,
						source: "verified",
						fingerprint: "test-pro",
					},
				},
			],
			default_profile_id: "profile-pro",
		};
		storeSelectors.projectionsByConversation = {
			"c-1": {
				context_usage: {
					input_tokens: 1_000,
					context_window: 10_000,
					cache_read_tokens: 0,
					model_profile_id: "profile-balanced",
				},
			},
			"c-2": {
				context_usage: {
					input_tokens: 2_000,
					context_window: 10_000,
					cache_read_tokens: 0,
					model_profile_id: "profile-balanced",
				},
			},
		};
		const { rerender, user } = renderWithProviders(
			<ChatWindow conversationId="c-1" />,
		);

		expect(
			screen.getByText("profile-balanced|profile-balanced"),
		).toBeInTheDocument();
		await user.click(screen.getByRole("button", { name: "Choose pro" }));
		expect(
			screen.getByText("profile-pro|profile-balanced"),
		).toBeInTheDocument();

		rerender(<ChatWindow conversationId={undefined} />);
		rerender(<ChatWindow conversationId="c-2" />);

		await waitFor(() =>
			expect(
				screen.getByText("profile-balanced|profile-balanced"),
			).toBeInTheDocument(),
		);
	});

	it("shows 'Start a conversation' CTA when no conversationId is set", () => {
		renderWithProviders(<ChatWindow conversationId={undefined} />);
		expect(
			screen.getByRole("heading", { name: /start a conversation/i }),
		).toBeInTheDocument();
		expect(screen.getByLabelText(/chat input/i)).toBeInTheDocument();
	});

	it("shows the agent-specific greeting when an agent name is provided", () => {
		renderWithProviders(
			<ChatWindow conversationId="c-1" agentName="SupportBot" />,
		);
		expect(
			screen.getByRole("heading", { name: /chat with supportbot/i }),
		).toBeInTheDocument();
	});
});

describe("ChatWindow — loading state", () => {
	it("renders skeletons while messages are loading", () => {
		messagesRef.isLoading = true;
		const { container } = renderWithProviders(
			<ChatWindow conversationId="c-1" />,
		);
		expect(
			container.querySelectorAll(".animate-pulse").length,
		).toBeGreaterThan(0);
	});

	it("does not cover an active optimistic turn with history skeletons", () => {
		messagesRef.isLoading = true;
		streamRef.isStreaming = true;
		const { container } = renderWithProviders(
			<ChatWindow conversationId="c-1" />,
		);

		expect(container.querySelectorAll(".animate-pulse")).toHaveLength(0);
	});
});

describe("ChatWindow — messages render & send", () => {
	it("focuses the linked receipt when access resolves after the messages", () => {
		messagesRef.data = [
			{ id: "q", role: "user", content: "Question", created_at: "2026-04-20T00:00:00Z" },
			{ id: "linked", role: "assistant", content: "Linked receipt", created_at: "2026-04-20T00:00:01Z" },
		];
		// The same messages move into a grouped turn once Chat confirms access.
		const { rerender } = renderWithProviders(<ChatWindow conversationId="c-1" readOnly />, {
			initialEntries: ["/chat/c-1#chat-message-linked"],
		});
		expect(screen.getByText("Linked receipt")).toHaveFocus();
		rerender(<ChatWindow conversationId="c-1" />);
		expect(screen.getByText("Linked receipt")).toHaveFocus();
		screen.getByText("Question").focus();
		messagesRef.data = [...messagesRef.data];
		rerender(<ChatWindow conversationId="c-1" />);
		expect(screen.getByText("Question")).toHaveFocus();
	});

	it("loads an older message window before focusing a linked receipt", async () => {
		messagesRef.data = [
			{
				id: "newer-message",
				role: "assistant",
				content: "Latest receipt",
				sequence: 201,
				created_at: "2026-04-20T00:00:00Z",
			},
		];
		messageWindowRef.mockResolvedValue([
			{
				id: "older-message",
				role: "assistant",
				content: "Linked historical receipt",
				sequence: 1,
				created_at: "2026-04-19T00:00:00Z",
			},
		]);

		renderWithProviders(<ChatWindow conversationId="c-1" />, {
			initialEntries: ["/chat/c-1#chat-message-older-message"],
		});

		await waitFor(() =>
			expect(messageWindowRef).toHaveBeenCalledWith("c-1", {
				beforeSequence: 201,
				limit: 200,
			}),
		);
		expect(storeSelectors.setMessages).toHaveBeenCalledWith(
			"c-1",
			expect.arrayContaining([
				expect.objectContaining({ id: "older-message" }),
				expect.objectContaining({ id: "newer-message" }),
			]),
		);
	});

	it("shows an immediate thinking activity line while the run is starting", () => {
		messagesRef.data = [
			{
				id: "m-1",
				role: "user",
				content: "Build a report",
				created_at: "2026-04-20T00:00:00Z",
			},
		];
		streamRef.isStreaming = true;

		renderWithProviders(<ChatWindow conversationId="c-1" />);

		expect(screen.getByText("Thinking…")).toHaveClass(
			"chat-activity-shimmer",
		);
	});

	it("collapses tool activity when the final response starts streaming", () => {
		messagesRef.data = [
			{
				id: "m-1",
				role: "user",
				content: "Build a report",
				created_at: "2026-04-20T00:00:00Z",
			},
			{
				id: "tool-1",
				role: "tool_call",
				tool_name: "create_text_artifact",
				tool_state: "completed",
				created_at: "2026-04-20T00:00:01Z",
			},
			{
				id: "assistant-final",
				role: "assistant",
				content: "I created the report.",
				is_streaming: true,
				created_at: "2026-04-20T00:00:02Z",
			},
		];
		streamRef.isStreaming = true;
		storeSelectors.streamingMessageIds = {
			"c-1": "assistant-final",
		};

		const { container } = renderWithProviders(
			<ChatWindow conversationId="c-1" />,
		);

		expect(screen.getByText("Responding…")).toBeInTheDocument();
		expect(
			screen.getByRole("button", { name: /Responding/i }),
		).toHaveAttribute("aria-expanded", "false");
		expect(container.querySelector(".grid-rows-\\[0fr\\]")).not.toBeNull();
	});

	it("renders messages returned from the hook", () => {
		messagesRef.data = [
			{
				id: "m-1",
				role: "user",
				content: "ping",
				created_at: "2026-04-20T00:00:00Z",
			},
			{
				id: "m-2",
				role: "assistant",
				content: "pong",
				created_at: "2026-04-20T00:00:01Z",
			},
		];

		renderWithProviders(<ChatWindow conversationId="c-1" />);

		// Stubbed ChatMessage emits a data-marker for each message.
		expect(screen.getByText("ping")).toBeInTheDocument();
		expect(screen.getByText("pong")).toBeInTheDocument();
	});

	it("hands a workflow tool card its tool call message", async () => {
		const toolCallMessage = {
			id: "m-3",
			role: "tool_call",
			tool_call_id: "tc-1",
			tool_name: "run_task",
			tool_state: "completed",
			tool_result: { answer: 42 },
			execution_id: "exec-1",
			created_at: "2026-04-20T00:00:02Z",
		};
		messagesRef.data = [
			{
				id: "m-1",
				role: "user",
				content: "ping",
				created_at: "2026-04-20T00:00:00Z",
			},
			{
				id: "m-2",
				role: "assistant",
				content: "",
				tool_calls: [{ id: "tc-1", name: "run_task", arguments: {} }],
				created_at: "2026-04-20T00:00:01Z",
			},
			toolCallMessage,
			{
				id: "m-4",
				role: "tool",
				content: "{}",
				tool_call_id: "tc-1",
				execution_id: "exec-1",
				created_at: "2026-04-20T00:00:03Z",
			},
			{
				id: "m-5",
				role: "assistant",
				content: "Done.",
				duration_ms: 1000,
				created_at: "2026-04-20T00:00:04Z",
			},
		];
		toolCardProps.mockClear();

		const { user } = renderWithProviders(
			<ChatWindow conversationId="c-1" />,
		);
		await user.click(screen.getByRole("button", { expanded: false }));

		expect(toolCardProps).toHaveBeenCalledWith(
			expect.objectContaining({
				executionId: "exec-1",
				toolCallMessage,
			}),
		);
	});

	it("keeps one routine receipt outside collapsed activity and ignores other tools", () => {
		const tool = {
			id: "tool-1", role: "tool_call", tool_name: "schedule_routine",
			tool_call_id: "schedule", tool_state: "completed",
			tool_result: { routine_id: "weekly" }, created_at: "2026-12-13T00:00:01Z",
		};
		messagesRef.data = [
			{ id: "user-1", role: "user", content: "Every Friday", created_at: "2026-12-13T00:00:00Z" },
			tool,
			{ ...tool, id: "tool-2", tool_call_id: "duplicate" },
			{ ...tool, id: "tool-3", tool_call_id: "other", tool_name: "search", tool_result: {routine_id: "other"} },
			{ id: "assistant-1", role: "assistant", content: "Scheduled.", duration_ms: 10, created_at: "2026-12-13T00:00:02Z" },
		];
		renderWithProviders(<ChatWindow conversationId="c-1" />);
		expect(screen.getByText("Scheduled weekly").closest("[inert]")).toBeNull();
		expect(screen.queryByText("Scheduled other")).toBeNull();
	});

	it("renders a persisted connection request without replaying the Chat turn", async () => {
		messagesRef.data = [
			{
				id: "user-1",
				role: "user",
				content: "Check my calendar",
				created_at: "2026-12-13T00:00:00Z",
			},
			{
				id: "tool-1",
				role: "tool_call",
				tool_call_id: "calendar-call",
				tool_name: "calendar_lookup",
				tool_state: "error",
				tool_result: {
					error: "Connect your calendar before continuing.",
					error_type: "needs_reauth",
					metadata: {
						kind: "integration",
						connection_id: "calendar-connection",
						connection_name: "Calendar",
						provider_display_name: "Microsoft 365",
						reauth_url:
							"/me/connections/integration/calendar-connection/connect",
						reason: "connect",
						requirement_ref: "integration:calendar:default",
					},
				},
				created_at: "2026-12-13T00:00:01Z",
			},
			{
				id: "assistant-1",
				role: "assistant",
				content: "I need your calendar connection before that step can continue.",
				duration_ms: 10,
				created_at: "2026-12-13T00:00:02Z",
			},
		];

		renderWithProviders(<ChatWindow conversationId="c-1" />);
		expect(screen.getByRole("button", { expanded: false })).toBeInTheDocument();
		expect(screen.getByTestId("needs-reauth-card").closest("[inert]")).toBeNull();
		expect(needsReauthCardProps).toHaveBeenCalledWith(
			expect.objectContaining({
				onConnected: undefined,
				metadata: expect.objectContaining({
					kind: "integration",
					connection_id: "calendar-connection",
					connection_name: "Calendar",
					provider_display_name: "Microsoft 365",
					reauth_url:
						"/me/connections/integration/calendar-connection/connect",
					reason: "connect",
					requirement_ref: "integration:calendar:default",
				}),
			}),
		);
		expect(streamRef.sendMessage).not.toHaveBeenCalled();
	});

	it("keeps routed activity after its user message despite clock skew", () => {
		messagesRef.data = [
			{
				id: "user-1",
				role: "user",
				content: "Route this",
				created_at: "2026-04-20T00:00:20Z",
			},
			{
				id: "assistant-1",
				role: "assistant",
				content: "Done",
				duration_ms: 1_000,
				created_at: "2026-04-20T00:00:10Z",
			},
		];
		storeSelectors.systemEventsByConversation = {
			"c-1": [
				{
					id: "route-1",
					type: "agent_switch",
					turnId: "user-1",
					timestamp: "2026-04-20T00:00:05Z",
				},
			],
		};

		const { container } = renderWithProviders(
			<ChatWindow conversationId="c-1" />,
		);
		const renderedItems = Array.from(
			container.querySelectorAll("[data-marker]"),
		).map((element) => element.getAttribute("data-marker"));

		expect(renderedItems).toEqual([
			"chat-message",
			"sys-event",
			"chat-message",
		]);
	});

	it("uses the persisted run summary duration even when its content is empty", () => {
		messagesRef.data = [
			{
				id: "m-1",
				role: "user",
				content: "Generate files",
				created_at: "2026-04-20T00:00:00Z",
			},
			{
				id: "m-2",
				role: "assistant",
				content: "I created the files.",
				created_at: "2026-04-20T00:00:01Z",
			},
			{
				id: "m-3",
				role: "assistant",
				content: "",
				duration_ms: 8_500,
				created_at: "2026-04-20T00:00:09Z",
			},
		];

		renderWithProviders(<ChatWindow conversationId="c-1" />);

		expect(screen.getByText("Worked for 9s")).toBeInTheDocument();
	});

	it("does not mark agent-switch activity complete before the run summary arrives", () => {
		messagesRef.data = [
			{
				id: "m-1",
				role: "user",
				content: "Check my tickets",
				created_at: "2026-04-20T00:00:00Z",
			},
		];
		storeSelectors.systemEventsByConversation = {
			"c-1": [
				{
					id: "event-1",
					type: "agent_switch",
					timestamp: "2026-04-20T00:00:01Z",
					agentName: "Work Tracking Agent",
					agentId: "agent-work",
					reason: "automatic",
				},
			],
		};
		streamRef.isStreaming = false;

		renderWithProviders(<ChatWindow conversationId="c-1" />);

		expect(screen.queryByText(/Worked for/i)).not.toBeInTheDocument();
	});

	it("forwards a typed message to the stream's sendMessage", async () => {
		messagesRef.data = [
			{
				id: "m-1",
				role: "user",
				content: "ping",
				created_at: "2026-04-20T00:00:00Z",
			},
		];

		renderWithProviders(<ChatWindow conversationId="c-1" />);

		const input = screen.getByLabelText(/chat input/i) as HTMLInputElement;
		fireEvent.change(input, { target: { value: "hello" } });
		fireEvent.keyDown(input, { key: "Enter" });

		await waitFor(() =>
			expect(streamRef.sendMessage).toHaveBeenCalledWith(
				"hello",
				"c-1",
				[],
				"profile-balanced",
			),
		);
	});

	it("stages a blank-draft conversation ID without waiting for a create request", async () => {
		renderWithProviders(<ChatWindow conversationId={undefined} />);

		const input = screen.getByLabelText(/chat input/i) as HTMLInputElement;
		fireEvent.change(input, { target: { value: "hello from draft" } });
		fireEvent.keyDown(input, { key: "Enter" });

		await waitFor(() => expect(streamRef.sendMessage).toHaveBeenCalled());
		expect(createConversationRef.mutateAsync).not.toHaveBeenCalled();
		expect(storeSelectors.setActiveConversation).toHaveBeenCalledWith(
			"test-id",
		);
		expect(storeSelectors.setActiveAgent).toHaveBeenCalledWith(null);
		expect(mockNavigate).toHaveBeenCalledWith("/chat/test-id", {
			state: { preserveChatDraft: true },
		});
		expect(streamRef.sendMessage).toHaveBeenCalledWith(
			"hello from draft",
			"test-id",
			[],
			"profile-balanced",
		);
		expect(streamRef.sendMessage.mock.invocationCallOrder[0]).toBeLessThan(
			storeSelectors.setActiveConversation.mock.invocationCallOrder[0],
		);
	});

	it("creates the conversation in the selected space before sending its first turn", async () => {
		createConversationRef.mutateAsync.mockResolvedValue({ id: "filed-chat", agent_id: null });
		renderWithProviders(<ChatWindow conversationId={undefined} newConversationSpaceId="active-space" />);
		const input = screen.getByLabelText(/chat input/i);
		fireEvent.change(input, { target: { value: "review" } });
		fireEvent.keyDown(input, { key: "Enter" });
		await waitFor(() => expect(streamRef.sendMessage).toHaveBeenCalledWith(
			"review", "filed-chat", [], "profile-balanced",
		));
		expect(createConversationRef.mutateAsync).toHaveBeenCalledWith({
			body: { channel: "chat", space_id: "active-space" },
		});
	});

	it("stages an attachment turn before activating its new conversation", async () => {
		const file = new File(["contents"], "notes.txt", {
			type: "text/plain",
		});
		const attachment = {
			id: "attachment-1",
			filename: "notes.txt",
			content_type: "text/plain",
			size_bytes: 8,
		};
		chatInputFilesRef.current = [file];
		createConversationRef.mutateAsync.mockResolvedValue({
			id: "new-conversation",
			agent_id: null,
		});
		attachmentServiceRef.upload.mockResolvedValue({
			attachments: [attachment],
		});
		renderWithProviders(<ChatWindow conversationId={undefined} />);

		const input = screen.getByLabelText(/chat input/i) as HTMLInputElement;
		fireEvent.change(input, { target: { value: "summarize this file" } });
		fireEvent.keyDown(input, { key: "Enter" });

		await waitFor(() => expect(streamRef.sendMessage).toHaveBeenCalled());
		expect(attachmentServiceRef.upload).toHaveBeenCalledWith(
			"new-conversation",
			[file],
		);
		expect(streamRef.sendMessage).toHaveBeenCalledWith(
			"summarize this file",
			"new-conversation",
			[attachment],
			"profile-balanced",
		);
		expect(streamRef.sendMessage.mock.invocationCallOrder[0]).toBeLessThan(
			storeSelectors.setActiveConversation.mock.invocationCallOrder[0],
		);
		expect(mockNavigate).toHaveBeenCalledWith("/chat/new-conversation", {
			state: { preserveChatDraft: true },
		});
	});
});

it("shows consecutive shared replies in order without inferring a run", () => {
	messagesRef.data = [
		{ id: "a", role: "user", content: "Can you check?" },
		{ id: "b", role: "assistant", content: "Checking." },
		{ id: "c", role: "tool", content: "Private result" },
		{ id: "d", role: "assistant", content: "Done." },
	];
	const { container } = renderWithProviders(<ChatWindow conversationId="c-1" readOnly />);
	expect(Array.from(container.querySelectorAll("[data-marker=chat-message]"), (m) => m.textContent))
		.toEqual(["Can you check?", "Checking.", "Done."]);
	expect(screen.queryByText(/Worked for/)).toBeNull();
	expect(screen.queryByLabelText("chat input")).toBeNull();
});

it("counts visible calls without manufacturing a duration from individual tool times", () => {
	messagesRef.data = [
		{ id: "a", role: "user", content: "Check the status." },
		{ id: "b", role: "tool_call", tool_name: "check", tool_call_id: "one", duration_ms: 250 },
		{ id: "c", role: "tool_call", tool_name: "check", tool_call_id: "two", duration_ms: 500 },
		{ id: "d", role: "assistant", content: "Done.", is_final: true },
	];
	renderWithProviders(<ChatWindow conversationId="c-1" />);
	expect(screen.getByRole("button", {name: "2 tool calls"})).toBeVisible();
	expect(screen.queryByText(/Worked for/)).toBeNull();
});

it("keeps the input hidden through loading and an empty shared history", () => {
	messagesRef.isLoading = true;
	const { rerender } = renderWithProviders(<ChatWindow conversationId="c-1" readOnly />);
	expect(screen.getByRole("status", { name: "Loading messages" })).toBeVisible();
	expect(screen.queryByLabelText("chat input")).toBeNull();

	messagesRef.isLoading = false;
	rerender(<ChatWindow conversationId="c-1" readOnly />);
	expect(screen.getByText("No Messages Yet")).toBeVisible();
	expect(screen.queryByLabelText("chat input")).toBeNull();
	expect(screen.queryByText(/Send a message to start/)).toBeNull();
});
