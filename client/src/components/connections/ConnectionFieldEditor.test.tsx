import { describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { renderWithProviders, screen } from "@/test-utils";
import type { components } from "@/lib/v1";
import { ConnectionFieldEditor } from "./ConnectionFieldEditor";

type Field = components["schemas"]["ConnectionField"];

function setup(initial: Field[] = []) {
	const changed = vi.fn();
	function Harness() {
		const [fields, setFields] = useState(initial);
		return (
			<ConnectionFieldEditor
				fields={fields}
				sourceIntegrations={["Microsoft 365", "Directory"]}
				onChange={(next) => {
					changed(next);
					setFields(next);
				}}
			/>
		);
	}
	return { ...renderWithProviders(<Harness />), changed };
}

const tenant = {
	key: "tenant_id",
	label: "Tenant ID",
	managed: true,
	source_integration: "Microsoft 365",
};
describe("ConnectionFieldEditor", () => {
	it("keeps focus while typing a new field key", async () => {
		const { user } = setup();
		await user.click(
			screen.getByRole("button", { name: "Add Connection Field" }),
		);
		const key = screen.getByLabelText("Connection field key 1");
		await user.type(key, "tenant_id");
		expect(screen.getByLabelText("Connection field key 1")).toHaveValue(
			"tenant_id",
		);
		expect(key).toHaveFocus();
	});
	it("changes the mapping, then clears it when a person or the organization supplies the field", async () => {
		const { user, changed } = setup([tenant]);
		const source = screen.getByRole("combobox", { name: "Value source 1" });
		expect(source).toHaveTextContent("Microsoft 365");
		expect(screen.getByLabelText("Connection field label 1")).toHaveValue(
			"Tenant ID",
		);
		expect(screen.getAllByRole("textbox")).toHaveLength(2);
		for (const [name, managed, source_integration] of [
			["Directory", true, "Directory"],
			["User at Sign-In", false, null],
			["Organization", true, null],
		] as const) {
			await user.click(source);
			await user.click(screen.getByRole("option", { name }));
			expect(changed).toHaveBeenLastCalledWith([
				{ ...tenant, managed, source_integration },
			]);
		}
	});
	it("retains the remaining field and source after a row is removed", async () => {
		const { user } = setup([
			tenant,
			{
				key: "region",
				label: "Region",
				managed: false,
				source_integration: null,
			},
		]);
		await user.click(
			screen.getByRole("button", { name: "Remove connection field 1" }),
		);
		expect(screen.getByLabelText("Connection field key 1")).toHaveValue(
			"region",
		);
		expect(screen.getByRole("combobox")).toHaveTextContent(
			"User at Sign-In",
		);
	});
});
