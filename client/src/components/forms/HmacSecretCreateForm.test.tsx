import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { HmacSecretCreateForm } from "./HmacSecretCreateForm";

it("preserves controlled entries on error, submits on Enter and locks pending controls", async () => {
	const user = userEvent.setup();
	const props = { name: "Preview", secret: "synthetic-only", signedFields: { mode: "all" as const, field: "" }, busy: false, creating: false, error: true, onName: vi.fn(), onSecret: vi.fn(), onSignedFields: vi.fn(), onSubmit: vi.fn(event => event.preventDefault()), onCancel: vi.fn() };
	const { rerender } = render(<HmacSecretCreateForm {...props} />);
	expect(screen.getByRole("alert")).toHaveTextContent("Your entries are still here");
	expect(screen.getByLabelText("Secret (optional)")).toHaveValue("synthetic-only");
	expect(screen.getByLabelText("Secret (optional)")).toHaveAttribute("type", "password");
	await user.keyboard("{Enter}");
	expect(props.onSubmit).toHaveBeenCalledOnce();
	rerender(<HmacSecretCreateForm {...props} busy creating error={false} />);
	expect(screen.getByLabelText("Name")).toBeDisabled();
	expect(screen.getByRole("radio", { name: "One Field" })).toBeDisabled();
	expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
	expect(screen.getByRole("button", { name: "Creating..." })).toBeDisabled();
});

it("requires a field name before creating a one-field secret", async () => {
	const user = userEvent.setup();
	const onSignedFields = vi.fn();
	const props = { name: "Agent", secret: "", busy: false, creating: false, error: false, onName: vi.fn(), onSecret: vi.fn(), onSignedFields, onSubmit: vi.fn(), onCancel: vi.fn() };
	const { rerender } = render(<HmacSecretCreateForm {...props} signedFields={{ mode: "all", field: "" }} />);
	expect(screen.getByText("Every link value is signed and verified.")).toBeInTheDocument();
	await user.click(screen.getByRole("radio", { name: "One Field" }));
	expect(onSignedFields).toHaveBeenCalledWith({ mode: "one", field: "" });
	rerender(<HmacSecretCreateForm {...props} signedFields={{ mode: "one", field: "" }} />);
	expect(screen.getByText("Only this field is verified. Other link values are untrusted.")).toBeInTheDocument();
	expect(screen.getByRole("button", { name: "Add" })).toBeDisabled();
	rerender(<HmacSecretCreateForm {...props} signedFields={{ mode: "one", field: "hmac" }} />);
	expect(screen.getByRole("alert")).toHaveTextContent("cannot be signed");
	expect(screen.getByRole("button", { name: "Add" })).toBeDisabled();
	rerender(<HmacSecretCreateForm {...props} signedFields={{ mode: "one", field: "agent_id" }} />);
	expect(screen.getByLabelText("Field Name")).toHaveValue("agent_id");
	expect(screen.getByRole("button", { name: "Add" })).toBeEnabled();
});
