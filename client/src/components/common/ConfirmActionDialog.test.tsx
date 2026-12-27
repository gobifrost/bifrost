import { createRef } from "react";
import { describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen, waitFor } from "@/test-utils";
import { ConfirmActionDialog } from "./ConfirmActionDialog";

const copy = {
	title: "Delete widget",
	description: "Delete “Blue”? This cannot be undone.",
	errorTitle: "Widget could not be deleted",
	action: "Delete",
	pendingAction: "Deleting…",
};

describe("ConfirmActionDialog", () => {
	it("locks while pending, then focuses the failure and offers a retry", async () => {
		let reject!: (error: Error) => void;
		const onConfirm = vi
			.fn()
			.mockImplementationOnce(
				() =>
					new Promise<void>((_resolve, fail) => {
						reject = fail;
					}),
			)
			.mockResolvedValue(undefined);
		const onOpenChange = vi.fn();
		const { user } = renderWithProviders(
			<ConfirmActionDialog
				{...copy}
				retryAction="Retry deletion"
				onConfirm={onConfirm}
				onOpenChange={onOpenChange}
			/>,
		);
		expect(
			screen.getByRole("alertdialog", { name: "Delete widget" }),
		).toHaveAccessibleDescription(copy.description);

		await user.click(screen.getByRole("button", { name: "Delete" }));
		expect(
			screen.getByRole("button", { name: "Deleting…" }),
		).toBeDisabled();
		expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
		await user.keyboard("{Escape}");
		expect(onOpenChange).not.toHaveBeenCalled();

		reject(new Error("Widget is in use"));
		await waitFor(() => expect(screen.getByRole("alert")).toHaveFocus());
		expect(screen.getByRole("alert")).toHaveTextContent(
			"Widget could not be deletedWidget is in use",
		);
		await user.click(
			screen.getByRole("button", { name: "Retry deletion" }),
		);
		expect(onConfirm).toHaveBeenCalledTimes(2);
		expect(screen.queryByRole("alert")).not.toBeInTheDocument();
	});

	it("reports Cancel and returns focus to the caller's control", async () => {
		const returnFocusRef = createRef<HTMLButtonElement>();
		const onOpenChange = vi.fn();
		const dialog = (open: boolean) => (
			<>
				<button ref={returnFocusRef}>Add widget</button>
				{open && (
					<ConfirmActionDialog
						{...copy}
						onConfirm={vi.fn()}
						onOpenChange={onOpenChange}
						returnFocusRef={returnFocusRef}
					/>
				)}
			</>
		);
		const { user, rerender } = renderWithProviders(dialog(true));
		await user.click(screen.getByRole("button", { name: "Cancel" }));
		expect(onOpenChange).toHaveBeenCalledWith(false);
		rerender(dialog(false));
		await waitFor(() => expect(returnFocusRef.current).toHaveFocus());
	});
});
