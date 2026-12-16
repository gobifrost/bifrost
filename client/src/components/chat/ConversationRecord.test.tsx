import { expect, it, vi } from "vitest";
import { fireEvent, renderWithProviders, screen } from "@/test-utils";
import { ConversationRecord } from "./ConversationRecord";

it("shows the agent as conversation context and groups deletion in chat actions", async () => {
	const { user } = renderWithProviders(
		<ConversationRecord
			conversation={{
				id: "conversation-1",
				agent_id: "agent-1",
				agent_name: "Support agent",
				title: "Review access",
				updated_at: "2026-12-08T12:00:00Z",
				last_message_preview: "I found two pending requests.",
				read_only: false,
			}}
			active={false}
			onSelect={vi.fn()}
			onDelete={vi.fn()}
		/>,
	);

	expect(screen.getByText("Support agent")).toBeInTheDocument();
	const timestamp = document.querySelector('time[datetime="2026-12-08T12:00:00Z"]');
	expect(timestamp?.parentElement).toHaveClass("text-right", "fine-hover:group-hover:opacity-0");
	expect(screen.getByText("Review access")).toHaveClass("truncate");
	await user.click(
		screen.getByRole("button", { name: "Chat actions for Review access" }),
	);
	expect(
		screen.getByRole("menuitem", { name: "Delete Chat" }),
	).toBeInTheDocument();
});

it("offers persisted organization controls in the chat actions menu", async () => {
	const onToggleNextUp = vi.fn();
	const { user } = renderWithProviders(
		<ConversationRecord
			conversation={{
				id: "conversation-1",
				agent_id: null,
				agent_name: null,
				title: "Review access",
				updated_at: "2026-12-08T12:00:00Z",
				last_message_preview: null,
				read_only: false,
			}}
			active={false}
			onSelect={vi.fn()}
			onDelete={vi.fn()}
			work={{
				nextUp: true,
				onToggleNextUp,
				onOpenSnooze: vi.fn(),
				onClearSnooze: vi.fn(),
				onSetLabel: vi.fn(),
			}}
		/>,
	);

	await user.click(
		screen.getByRole("button", { name: "Chat actions for Review access" }),
	);
	await user.click(
		screen.getByRole("menuitem", { name: "Remove from Next Up" }),
	);

	expect(onToggleNextUp).toHaveBeenCalledOnce();
	await user.click(
		screen.getByRole("button", { name: "Chat actions for Review access" }),
	);
	expect(screen.getByRole("menuitem", { name: "Snooze…" })).toBeInTheDocument();
});

it("opens the focused chat actions from a native context-menu gesture or keyboard", async () => {
	const conversation = {
		id: "conversation-1",
		agent_id: null,
		agent_name: null,
		title: "Review access",
		updated_at: "2026-12-08T12:00:00Z",
		last_message_preview: null,
		read_only: false,
	};
	const onDelete = vi.fn();
	const { user } = renderWithProviders(
		<ConversationRecord
			conversation={conversation}
			active={false}
			onSelect={vi.fn()}
			onDelete={onDelete}
		/>,
	);

	const chat = screen.getByRole("button", { name: "Open Review access" });
	fireEvent.contextMenu(chat);
	await user.click(screen.getByRole("menuitem", { name: "Delete Chat" }));
	expect(onDelete).toHaveBeenCalledWith(conversation);

	chat.focus();
	await user.keyboard("{Shift>}{F10}{/Shift}");
	expect(screen.getByRole("menuitem", { name: "Delete Chat" })).toBeInTheDocument();
	expect(screen.getByRole("menuitem", { name: "Copy Chat Link" })).toBeInTheDocument();
});

it("moves a focused reorder handle with the arrow keys", async () => {
	const onMoveEarlier = vi.fn();
	const onMoveLater = vi.fn();
	const { user } = renderWithProviders(
		<ConversationRecord
			conversation={{
				id: "conversation-1",
				agent_id: null,
				agent_name: null,
				title: "Review access",
				updated_at: "2026-12-08T12:00:00Z",
				last_message_preview: null,
				read_only: false,
			}}
			active={false}
			onSelect={vi.fn()}
			onDelete={vi.fn()}
			work={{
				nextUp: false,
				onToggleNextUp: vi.fn(),
				onOpenSnooze: vi.fn(),
				onClearSnooze: vi.fn(),
				onSetLabel: vi.fn(),
				onMoveEarlier,
				onMoveLater,
			}}
			drag={{ onDrop: vi.fn() }}
		/>,
	);

	const handle = screen.getByRole("button", { name: "Reorder Review access" });
	handle.focus();
	await user.keyboard("{ArrowUp}{ArrowDown}");

	expect(onMoveEarlier).toHaveBeenCalledOnce();
	expect(onMoveLater).toHaveBeenCalledOnce();
});

it("offers only a link for shared read-only correspondence", async () => {
	const { user } = renderWithProviders(
		<ConversationRecord
			conversation={{
				id: "shared",
				title: "Ticket 123",
				updated_at: "2026-12-08T12:00:00Z",
				read_only: true,
				source_label: "Public Ticket",
			}}
			active={false}
			onSelect={vi.fn()}
			onDelete={vi.fn()}
			work={{
				nextUp: false,
				onToggleNextUp: vi.fn(),
				onOpenSnooze: vi.fn(),
				onClearSnooze: vi.fn(),
				onSetLabel: vi.fn(),
			}}
		/>,
	);
	expect(screen.getByText("Public Ticket")).toBeVisible();
	expect(screen.getByText("Read Only")).toBeVisible();
	await user.click(screen.getByRole("button", { name: "Chat actions for Ticket 123" }));
	expect(screen.getAllByRole("menuitem")).toHaveLength(1);
	expect(screen.getByRole("menuitem", { name: "Copy Chat Link" })).toBeVisible();
});
