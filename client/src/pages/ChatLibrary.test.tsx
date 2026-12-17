import { describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";

vi.mock("@/components/chat/ChatLayout", () => ({
	ChatLayout: ({ view }: { view?: string }) => <div>Chat layout: {view}</div>,
}));

import { ChatLibrary } from "./ChatLibrary";

describe("ChatLibrary", () => {
	it.each(["artifacts", "routines"] as const)(
		"opens the %s library",
		(view) => {
			renderWithProviders(<ChatLibrary view={view} />);
			expect(
				screen.getByText(`Chat layout: ${view}`),
			).toBeInTheDocument();
		},
	);
});
