import { describe, expect, it } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";

import {
	ChatRunActivity,
	formatRunDuration,
	getActiveRunLabel,
} from "./ChatRunActivity";

describe("ChatRunActivity", () => {
	it("shows the immediate shimmering thinking state without a spinner", () => {
		renderWithProviders(<ChatRunActivity isActive />);

		const status = screen.getByText("Thinking…");
		expect(status).toHaveClass("chat-activity-shimmer");
		expect(screen.queryByRole("button")).toBeNull();
		expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
	});

	it("describes an active delegation without displaying its internal tool name", () => {
		expect(getActiveRunLabel("delegate_to_specialist")).toBe("Consulting a specialist…");
	});

	it("uses semantic artifact generation copy", () => {
		expect(
			getActiveRunLabel("create_text_artifact", {
				filename: "Welcome Page.html",
				format: "html",
			}),
		).toBe("Generating HTML…");
		expect(
			getActiveRunLabel("create_text_artifact", {
				filename: "Report.md",
				format: "markdown",
			}),
		).toBe("Generating Markdown…");
		expect(getActiveRunLabel("create_image_artifact", {})).toBe(
			"Generating image…",
		);
		expect(getActiveRunLabel("create_video_artifact", {})).toBe(
			"Starting video generation…",
		);
	});

	it("collapses completed details behind elapsed time", async () => {
		const { user } = renderWithProviders(
			<ChatRunActivity isActive={false} durationMs={74_000}>
				<span>create_text_artifact</span>
			</ChatRunActivity>,
		);

		expect(screen.getByText("Worked for 1m 14s")).toBeInTheDocument();
		const collapsedDetail = screen
			.getByText("create_text_artifact")
			.closest('[aria-hidden="true"]');
		expect(collapsedDetail).toHaveClass("grid-rows-[0fr]", "opacity-0");
		await user.click(screen.getByRole("button"));
		const detail = screen
			.getByText("create_text_artifact")
			.closest('[aria-hidden="false"]');
		expect(detail).toHaveClass("grid-rows-[1fr]", "opacity-100");
		const detailContent = screen.getByText("create_text_artifact").parentElement;
		expect(screen.getByRole("button")).toHaveAttribute("aria-controls", detail?.id);
		expect(detailContent).toBeVisible();
		// Regression: the clipping wrapper must use overflow-clip, not
		// overflow-hidden, so focus/scrollIntoView inside the expanding grid
		// cannot scroll the page and move a tool control under the pointer.
		const clipWrapper = screen
			.getByText("create_text_artifact")
			.closest(".min-h-0");
		expect(clipWrapper).toHaveClass("overflow-clip");
		expect(clipWrapper).not.toHaveClass("overflow-hidden");
	});

	it("keeps running activity collapsed until the user expands it", async () => {
		const { user } = renderWithProviders(
			<ChatRunActivity isActive>
				<span>Ran commands</span>
			</ChatRunActivity>,
		);

		const collapsedDetail = screen
			.getByText("Ran commands")
			.closest('[aria-hidden="true"]');
		expect(collapsedDetail).toHaveClass(
			"grid-rows-[0fr]",
			"opacity-0",
			"duration-200",
		);
		expect(screen.getByRole("button")).toHaveAttribute(
			"aria-expanded",
			"false",
		);

		await user.click(screen.getByRole("button"));
		const expandedDetail = screen
			.getByText("Ran commands")
			.closest('[aria-hidden="false"]');
		expect(expandedDetail).toHaveClass("grid-rows-[1fr]", "duration-300");
		expect(screen.getByRole("button")).toHaveAttribute(
			"aria-expanded",
			"true",
		);
	});
});

describe("formatRunDuration", () => {
	it("formats short and minute-scale runs", () => {
		expect(formatRunDuration(500)).toBe("less than a second");
		expect(formatRunDuration(125_000)).toBe("2m 5s");
	});
});

it("pairs measured run time with the recorded call count", () => {
	renderWithProviders(
		<ChatRunActivity isActive={false} durationMs={8200} toolCount={1}>
			<span>Look up status</span>
		</ChatRunActivity>,
	);
	expect(screen.getByRole("button", { name: "Worked for 8s 1 tool call" })).toBeVisible();
});
