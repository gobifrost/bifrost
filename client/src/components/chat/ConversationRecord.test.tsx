import { expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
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
			}}
			active={false}
			onSelect={vi.fn()}
			onDelete={vi.fn()}
		/>,
	);

	expect(screen.getByText("Support agent")).toBeInTheDocument();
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
