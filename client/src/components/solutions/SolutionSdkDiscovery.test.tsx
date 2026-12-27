import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { SolutionSdkDiscovery } from "./SolutionSdkDiscovery";

describe("SolutionSdkDiscovery", () => {
	it("documents published module exports with direct and bound-client syntax", () => {
		render(
			<SolutionSdkDiscovery
				solutionId="b6e52154-6317-4724-a4d0-5f4f000f2d12"
				solutionSlug="bifrost-docs"
				module_name="bifrost_docs"
				allow_sdk_access
				sdk_exports={{
					records: {
						upsert: {
							path: "modules/bifrost_docs.py",
							signature: "(records: list) -> dict",
							description:
								"Create or update a documentation record.",
						},
					},
				}}
			/>,
		);

		expect(screen.getByText("Solution SDK")).toBeInTheDocument();
		expect(screen.getByText("records.upsert")).toBeInTheDocument();
		expect(screen.getByText("(records: list) -> dict")).toBeInTheDocument();
		expect(
			screen.getByText("Create or update a documentation record."),
		).toBeInTheDocument();
		expect(screen.getByLabelText("Direct SDK usage")).toHaveTextContent(
			"from solutions.bifrost_docs import records await records.upsert(...)",
		);
		expect(screen.getByLabelText("Bound SDK usage")).toHaveTextContent(
			"docs = await solutions.bind('bifrost-docs', installation_id='b6e52154-6317-4724-a4d0-5f4f000f2d12') await docs.records.upsert(...)",
		);
		expect(
			screen.getByRole("button", { name: /copy direct sdk usage/i }),
		).toBeInTheDocument();
	});

	it("explains when SDK access is disabled", () => {
		render(
			<SolutionSdkDiscovery
				solutionId="b6e52154-6317-4724-a4d0-5f4f000f2d12"
				solutionSlug="bifrost-docs"
				module_name="bifrost_docs"
				sdk_exports={{}}
				allow_sdk_access={false}
			/>,
		);

		expect(screen.getByText("SDK access is disabled")).toBeInTheDocument();
		expect(
			screen.getByText(/enable Allow SDK access/i),
		).toBeInTheDocument();
		expect(
			screen.queryByLabelText("Direct SDK usage"),
		).not.toBeInTheDocument();
	});
});
