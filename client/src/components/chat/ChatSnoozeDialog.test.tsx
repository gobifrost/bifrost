import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent } from "@testing-library/react";
import { renderWithProviders, screen } from "@/test-utils";

vi.mock("@/components/ui/date-time-picker", () => ({
	DateTimePicker: ({
		onChange,
		ariaLabel,
	}: {
		onChange: (date: Date | null) => void;
		ariaLabel?: string;
	}) => (
		<button
			type="button"
			aria-label={ariaLabel}
			onClick={() => onChange(new Date(Date.now() - 60_000))}
		>
			Choose past time
		</button>
	),
}));

import { ChatSnoozeDialog } from "./ChatSnoozeDialog";

afterEach(() => {
	vi.useRealTimers();
});

describe("ChatSnoozeDialog", () => {
	it("snoozes with the local In 1 Hour preset", async () => {
		vi.useFakeTimers();
		vi.setSystemTime(new Date(2026, 0, 5, 10, 15));
		const onSnooze = vi.fn().mockResolvedValue(undefined);
		const onOpenChange = vi.fn();
		renderWithProviders(
			<ChatSnoozeDialog
				open
				onOpenChange={onOpenChange}
				onSnooze={onSnooze}
			/>,
		);

		fireEvent.click(screen.getByRole("button", { name: "In 1 Hour" }));
		await Promise.resolve();

		expect(onSnooze).toHaveBeenCalledWith(
			new Date(2026, 0, 5, 11, 15).toISOString(),
		);
		expect(onOpenChange).toHaveBeenCalledWith(false);
	});

	it("keeps the dialog open and explains when a custom time is in the past", async () => {
		const onSnooze = vi.fn().mockResolvedValue(undefined);
		const { user } = renderWithProviders(
			<ChatSnoozeDialog open onOpenChange={vi.fn()} onSnooze={onSnooze} />,
		);

		await user.click(
			screen.getByRole("button", { name: "Choose Snooze Date and Time" }),
		);
		await user.click(screen.getByRole("button", { name: "Snooze Until" }));

		expect(screen.getByRole("alert")).toHaveTextContent(
			"Choose a future date and time.",
		);
		expect(onSnooze).not.toHaveBeenCalled();
		expect(screen.getByRole("dialog", { name: "Snooze Chat" })).toBeVisible();
	});
});
