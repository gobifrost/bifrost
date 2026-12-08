import { expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { ArtifactRecord } from "./ArtifactRecord";
import type { ChatArtifactPublic } from "@/services/chatAttachments";

it("links an artifact back to its source chat when the origin is available", () => {
	const artifact: ChatArtifactPublic = {
		id: "artifact-1",
		filename: "review.md",
		content_type: "text/markdown",
		size_bytes: 42,
		kind: "artifact",
		conversation_id: "conversation-1",
		conversation_title: "Appointment review",
		created_at: "2026-12-06T12:00:00Z",
	};

	renderWithProviders(
		<ArtifactRecord
			artifact={artifact}
			onPreview={vi.fn()}
			onRename={vi.fn()}
			onDelete={vi.fn()}
		/>,
	);

	expect(
		screen.getByRole("link", { name: "Appointment review" }),
	).toHaveAttribute("href", "/chat/conversation-1");
});
