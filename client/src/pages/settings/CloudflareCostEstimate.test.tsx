import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { CloudflareCostEstimate } from "./CloudflareCostEstimate";

describe("CloudflareCostEstimate", () => {
	it("uses the published rates for a 730-hour worker and a fleet at the limit", () => {
		render(<CloudflareCostEstimate maxWorkers={2} />);
		expect(screen.getByText("$27.75–$80.31 / month")).toBeVisible();
		expect(screen.getByText("$55.50–$160.62 / month")).toBeVisible();
	});

	it("shows the running rate and labels links that open in a new tab", () => {
		render(<CloudflareCostEstimate maxWorkers={1} />);
		expect(screen.getByText("$0.038–$0.110 / hour")).toBeVisible();
		for (const link of screen.getAllByRole("link", { name: /opens in a new tab/ })) {
			expect(link).toHaveAttribute("target", "_blank");
		}
	});

	it("omits dollar amounts for a different worker profile", () => {
		render(<CloudflareCostEstimate maxWorkers={2} memoryLimitBytes={8 * 1024 ** 3} />);
		expect(screen.getByText("This estimate is available for the standard 4 GiB profile.")).toBeVisible();
		expect(screen.queryByText(/\$27\.75/)).not.toBeInTheDocument();
	});
});
