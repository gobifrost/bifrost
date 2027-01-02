import { expect, it, vi } from "vitest";
import { renderWithProviders, screen, waitFor } from "@/test-utils";
import { OAuthFieldLabel } from "./OAuthFieldLabel";

it("opens field help with focus or a tap and leaves the input label and form intact", async () => {
	const submit = vi.fn();
	const { user } = renderWithProviders(
		<form onSubmit={submit}>
			<OAuthFieldLabel
				htmlFor="key"
				help="Copy this value from your provider."
			>
				Key ID
			</OAuthFieldLabel>
			<input id="key" />
		</form>,
	);
	await user.tab();
	const help = screen.getByRole("button", { name: "Help for Key ID" });
	expect(help).toHaveFocus();
	expect(await screen.findByRole("tooltip")).toHaveTextContent(
		"Copy this value",
	);
	await user.keyboard("{Escape}");
	await waitFor(() => expect(screen.queryByRole("tooltip")).toBeNull());
	await user.pointer([{ target: help, keys: "[TouchA]" }]);
	expect(await screen.findByRole("tooltip")).toBeVisible();
	await user.click(screen.getByRole("textbox", { name: "Key ID" }));
	await waitFor(() => expect(screen.queryByRole("tooltip")).toBeNull());
	expect(submit).not.toHaveBeenCalled();
});
