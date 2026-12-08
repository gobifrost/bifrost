import { describe, it, expect } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { ChatSystemEvent, type SystemEvent } from "./ChatSystemEvent";

function makeEvent(overrides: Partial<SystemEvent>): SystemEvent {
	return {
		id: "evt-1",
		type: "info",
		timestamp: "2026-04-20T12:00:00Z",
		...overrides,
	};
}

it("suppresses older agent-switch events", () => {
	renderWithProviders(
		<ChatSystemEvent event={makeEvent({ type: "agent_switch", agentName: "DevBot" })} />,
	);
	expect(screen.queryByText("DevBot")).toBeNull();
});

describe("ChatSystemEvent — error", () => {
	it("renders the error message text", () => {
		renderWithProviders(
			<ChatSystemEvent
				event={makeEvent({ type: "error", error: "Connection lost" })}
			/>,
		);
		expect(screen.getByText("Connection lost")).toBeInTheDocument();
	});

	it("falls back to a generic message when no error text is provided", () => {
		renderWithProviders(
			<ChatSystemEvent event={makeEvent({ type: "error" })} />,
		);
		expect(screen.getByText(/an error occurred/i)).toBeInTheDocument();
	});
});

describe("ChatSystemEvent — info", () => {
	it("renders the info message", () => {
		renderWithProviders(
			<ChatSystemEvent
				event={makeEvent({ type: "info", message: "Thinking..." })}
			/>,
		);
		expect(screen.getByText("Thinking...")).toBeInTheDocument();
	});
});
