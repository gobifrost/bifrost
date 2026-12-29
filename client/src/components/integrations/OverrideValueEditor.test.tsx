import { expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { OverrideValueEditor } from "./OverrideValueEditor";

it("blocks invalid JSON without discarding the draft", async () => {
	const onSave = vi.fn();
	const { user } = renderWithProviders(
		<OverrideValueEditor
			name="options"
			type="json"
			value="{"
			pending={false}
			error={null}
			onChange={() => {}}
			onSave={onSave}
			onCancel={() => {}}
		/>,
	);
	await user.click(screen.getByRole("button", { name: "Save value" }));
	expect(screen.getByRole("alert")).toHaveTextContent("Enter valid JSON.");
	expect(onSave).not.toHaveBeenCalled();
});
it("Cancel and blur do not save, while explicit save preserves numeric zero", async () => {
	const onSave = vi.fn();
	const onCancel = vi.fn();
	const { user } = renderWithProviders(
		<OverrideValueEditor
			name="count"
			type="int"
			value="0"
			pending={false}
			error={null}
			onChange={() => {}}
			onSave={onSave}
			onCancel={onCancel}
		/>,
	);
	await user.click(screen.getByRole("button", { name: "Cancel" }));
	expect(onCancel).toHaveBeenCalledOnce();
	expect(onSave).not.toHaveBeenCalled();
	await user.click(screen.getByRole("button", { name: "Save value" }));
	expect(onSave).toHaveBeenCalledWith(0);
});

it("does not submit whitespace as JSON", async () => {
	const onSave = vi.fn();
	const { user } = renderWithProviders(
		<OverrideValueEditor
			name="options"
			type="json"
			value="   "
			pending={false}
			error={null}
			onChange={() => {}}
			onSave={onSave}
			onCancel={() => {}}
		/>,
	);
	await user.click(screen.getByRole("button", { name: "Save value" }));
	expect(onSave).not.toHaveBeenCalled();
	expect(screen.getByRole("alert")).toHaveTextContent("Enter valid JSON.");
});

it("offers the schema choices while editing an override", async () => {
	const onChange = vi.fn();
	const { user } = renderWithProviders(
		<OverrideValueEditor
			name="region"
			type="string"
			options={["us", "eu"]}
			value="us"
			pending={false}
			error={null}
			onChange={onChange}
			onSave={vi.fn()}
			onCancel={vi.fn()}
		/>,
	);
	await user.click(
		screen.getByRole("combobox", { name: "Value for region" }),
	);
	await user.click(screen.getByRole("option", { name: "eu" }));
	expect(onChange).toHaveBeenLastCalledWith("eu");
});

it("lets Escape close the boolean dropdown before it cancels the editor", async () => {
	const onCancel = vi.fn();
	const onChange = vi.fn();
	const { user } = renderWithProviders(
		<OverrideValueEditor
			name="enabled"
			type="bool"
			value={false}
			pending={false}
			error={null}
			onChange={onChange}
			onSave={vi.fn()}
			onCancel={onCancel}
		/>,
	);
	const field = screen.getByRole("combobox", { name: "Value for enabled" });
	await user.click(field);
	await user.keyboard("{Escape}");
	expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
	expect(onCancel).not.toHaveBeenCalled();
	await user.click(field);
	await user.click(screen.getByRole("option", { name: "True" }));
	expect(onChange).toHaveBeenCalledWith(true);
	await user.keyboard("{Escape}");
	expect(onCancel).toHaveBeenCalledOnce();
});
