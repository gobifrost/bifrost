import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ChatStartWorkList } from "./ChatStartWorkList";

const state = vi.hoisted(() => ({ space: null as string | null }));
vi.mock("@/hooks/useChat", () => ({
	useConversations: () => ({ data: [
		{ id: "a", title: "Review PR", space_id: "repo" },
		{ id: "b", title: "Confirm window", space_id: "service" },
		{ id: "c", title: "Deferred review", space_id: "repo" },
	] }),
}));
vi.mock("./useChatSpaces", () => ({
	useSnoozedChats: () => new Set(["c"]),
	useChatSpaceSelection: () => ({ selectedSpaceId: state.space }),
	useChatSpaces: () => ({ spaces: [{ id: "repo", name: "Bifrost" }, { id: "service", name: "Service" }] }),
	useChatWorkPreferences: () => ({
		order: ["b", "c", "a", "missing"],
		preferences: { a: { next_up: true, label: "Review" }, b: { next_up: true }, c: { next_up: true, defer_until: "2099-01-01" } },
	}),
}));

describe("ChatStartWorkList", () => {
	beforeEach(() => { state.space = null; });
	it("opens the real chats in personal order, skipping snoozed and unavailable ones", () => {
		render(<MemoryRouter><ChatStartWorkList /></MemoryRouter>);
		const links = within(screen.getByRole("navigation", {name: "Resume Next Up"})).getAllByRole("link");
		expect(links.map(link => link.getAttribute("href"))).toEqual(["/chat/b", "/chat/a"]);
		expect(links[0]).toHaveAccessibleName("Confirm window Service");
		expect(links[1]).toHaveAccessibleName("Review PR Bifrost Review");
	});
	it("filters to the selected space without repeating its name in each row", () => {
		state.space = "repo";
		render(<MemoryRouter><ChatStartWorkList /></MemoryRouter>);
		expect(screen.getAllByRole("link")).toHaveLength(1);
		expect(screen.getByRole("link")).toHaveAccessibleName("Review PR Review");
	});
});
