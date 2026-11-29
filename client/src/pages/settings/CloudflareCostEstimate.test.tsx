import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { CloudflareCostEstimate } from "./CloudflareCostEstimate";

describe("CloudflareCostEstimate", () => {
	it("uses the published rates for a 730-hour worker and a fleet at the limit", () => {
		render(<CloudflareCostEstimate maxWorkers={2} />);
		expect(screen.getByText("$27.75–$54.03 / month")).toBeVisible();
		expect(screen.getByText("$55.50–$108.06 / month")).toBeVisible();
	});

	it("updates for scale-to-zero and handles incomplete input", async () => {
		const user = userEvent.setup();
		render(<CloudflareCostEstimate maxWorkers={1} />);
		const hours = screen.getByRole("spinbutton", { name: "Monthly Running Hours per Worker" });
		await user.clear(hours);
		expect(hours).toHaveAttribute("aria-invalid", "true");
		await user.type(hours, "0");
		expect(screen.getByText("$0.00 / month")).toBeVisible();
	});

	it("omits dollar amounts for a different worker profile", () => {
		render(<CloudflareCostEstimate maxWorkers={2} memoryLimitBytes={8 * 1024 ** 3} />);
		expect(screen.getByText("This estimate is available for the standard 4 GiB profile.")).toBeVisible();
		expect(screen.queryByText(/\$27\.75/)).not.toBeInTheDocument();
	});
});
