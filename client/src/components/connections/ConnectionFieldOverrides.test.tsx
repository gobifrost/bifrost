import { describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { renderWithProviders, screen } from "@/test-utils";
import { ConnectionFieldOverrides } from "./ConnectionFieldOverrides";

describe("ConnectionFieldOverrides", () => {
	it("shows only managed fields and records an organization override", async () => {
		const onChange = vi.fn();
		function Harness() {
			const [values, setValues] = useState<Record<string, string>>({});
			return (
				<ConnectionFieldOverrides
					fields={[
						{
							key: "tenant_id",
							label: "Tenant ID",
							managed: true,
							source_integration: "Microsoft 365",
						},
						{
							key: "workspace_id",
							label: "Workspace ID",
							managed: false,
							source_integration: null,
						},
					]}
					values={values}
					onChange={(next) => {
						onChange(next);
						setValues(next);
					}}
				/>
			);
		}
		const { user } = renderWithProviders(<Harness />);

		expect(screen.getByText("Mapped from Microsoft 365")).toBeVisible();
		expect(
			screen.queryByLabelText("Workspace ID override"),
		).not.toBeInTheDocument();

		await user.type(
			screen.getByLabelText("Tenant ID override"),
			"tenant-a",
		);
		expect(onChange).toHaveBeenLastCalledWith({ tenant_id: "tenant-a" });
		expect(screen.getByText("Organization override")).toBeVisible();
		await user.click(
			screen.getByRole("button", { name: "Clear Tenant ID override" }),
		);
		expect(onChange).toHaveBeenLastCalledWith({});
		expect(screen.getByText("Mapped from Microsoft 365")).toBeVisible();
	});
});
