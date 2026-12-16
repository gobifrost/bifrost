import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { SolutionSetupChecklist } from "./SolutionSetupChecklist";
import type { SolutionSetupItem } from "@/services/solutions";

const requiredUnset: SolutionSetupItem = {
	key: "api_key",
	type: "secret",
	required: true,
	is_set: false,
	kind: "config",
	has_oauth: false,
	connected: false,
	connection_kind: "integration",
	needs_admin_setup: false,
};

const optionalSet: SolutionSetupItem = {
	key: "timeout",
	type: "int",
	required: false,
	is_set: true,
	kind: "config",
	has_oauth: false,
	connected: false,
	connection_kind: "integration",
	needs_admin_setup: false,
};

const endpointKeyItem: SolutionSetupItem = {
	key: "11111111-1111-1111-1111-111111111111",
	type: "workflow_endpoint_key",
	required: true,
	is_set: false,
	kind: "workflow_endpoint_key",
	has_oauth: false,
	connected: false,
	connection_kind: "integration",
	needs_admin_setup: false,
	workflow_id: "11111111-1111-1111-1111-111111111111",
	workflow_name: "Inbound Sync",
	allowed_methods: ["GET", "POST"],
};

describe("SolutionSetupChecklist", () => {
	it("lists required-unset configs and shows a Set control", () => {
		render(
			<SolutionSetupChecklist
				items={[requiredUnset]}
				setupComplete={false}
				onSet={() => {}}
			/>,
		);
		expect(screen.getByText("api_key")).toBeInTheDocument();
		expect(screen.getByRole("button", { name: /set/i })).toBeInTheDocument();
	});

	it("uses a password input for secret-type configs", () => {
		render(
			<SolutionSetupChecklist
				items={[requiredUnset]}
				setupComplete={false}
				onSet={() => {}}
			/>,
		);
		expect(screen.getByTestId("config-value-input-api_key")).toHaveAttribute(
			"type",
			"password",
		);
	});

	it("shows a check icon and no Set button for already-set configs", () => {
		render(
			<SolutionSetupChecklist
				items={[optionalSet]}
				setupComplete={false}
				onSet={() => {}}
			/>,
		);
		expect(screen.getByText("timeout")).toBeInTheDocument();
		// A "Set" button only appears when value entered; the input exists but button isn't visible yet
		expect(screen.queryByRole("button", { name: /^set$/i })).not.toBeInTheDocument();
	});

	it("calls onSet with the key and entered value", async () => {
		const onSet = vi.fn().mockResolvedValue(undefined);
		render(
			<SolutionSetupChecklist
				items={[requiredUnset]}
				setupComplete={false}
				onSet={onSet}
			/>,
		);
		const input = screen.getByTestId("config-value-input-api_key");
		await userEvent.type(input, "mysecret");
		await userEvent.click(screen.getByRole("button", { name: /set/i }));
		expect(onSet).toHaveBeenCalledWith("api_key", "mysecret");
	});

	it("shows a completed banner when setupComplete is true", () => {
		render(
			<SolutionSetupChecklist
				items={[{ ...requiredUnset, is_set: true }]}
				setupComplete={true}
				onSet={() => {}}
			/>,
		);
		expect(screen.getByTestId("setup-complete-banner")).toBeInTheDocument();
	});

	it("shows the default value as placeholder hint when not set", () => {
		render(
			<SolutionSetupChecklist
				items={[{ key: "region", type: "string", required: false, is_set: false, default: "us-east-1", kind: "config", has_oauth: false, connected: false, connection_kind: "integration", needs_admin_setup: false }]}
				setupComplete={false}
				onSet={() => {}}
			/>,
		);
		expect(screen.getByPlaceholderText(/us-east-1/)).toBeInTheDocument();
	});

	it("shows managed field sources and defers unresolved personal fields", () => {
		render(
			<SolutionSetupChecklist
				items={[{
					...optionalSet,
					key: "Calendar",
					kind: "connection",
					type: "integration",
					connection_fields: [
						{ key: "tenant_id", label: "Tenant ID", managed: true, source: "mapping" },
						{ key: "workspace_id", label: "Workspace ID", managed: false, source: "missing" },
					],
				}]}
				setupComplete={true}
				onSet={() => {}}
			/>,
		);

		expect(screen.getByText("Organization mapping")).toBeInTheDocument();
		expect(
			screen.getByText("Each person supplies this when they connect"),
		).toBeInTheDocument();
	});

	it("renders workflow endpoint key requirements and calls generate", async () => {
		const onGenerateWorkflowKey = vi.fn().mockResolvedValue(undefined);
		render(
			<SolutionSetupChecklist
				items={[endpointKeyItem]}
				setupComplete={false}
				onSet={() => {}}
				onGenerateWorkflowKey={onGenerateWorkflowKey}
			/>,
		);

		expect(screen.getByText("Inbound Sync")).toBeInTheDocument();
		expect(screen.getByText(/GET, POST endpoint callers/)).toBeInTheDocument();
		await userEvent.click(
			screen.getByRole("button", { name: /generate endpoint key/i }),
		);
		expect(onGenerateWorkflowKey).toHaveBeenCalledWith(
			"11111111-1111-1111-1111-111111111111",
		);
	});
});


it("masks secret defaults and retains failed setup input for retry", async () => {
	let rejectSave!: (reason: Error) => void;
	const onSet = vi.fn().mockImplementationOnce(() => new Promise<void>((_resolve, reject) => { rejectSave = reject; })).mockResolvedValueOnce(undefined);
	render(<SolutionSetupChecklist items={[{ ...requiredUnset, default: "synthetic-default" }]} setupComplete={false} onSet={onSet} />);
	const input = screen.getByLabelText("api_key");
	expect(input).toHaveAttribute("type", "password");
	expect(input).not.toHaveAttribute("placeholder", "Default: synthetic-default");
	await userEvent.type(input, "synthetic-value{Enter}");
	expect(input).toBeDisabled();
	rejectSave(new Error("Synthetic failure"));
	expect(await screen.findByRole("alert")).toHaveTextContent("Your entry is ready to retry");
	expect(input).toHaveValue("synthetic-value");
	await userEvent.click(screen.getByRole("button", { name: "Retry setting api_key" }));
	await waitFor(() => expect(input).toHaveValue(""));
	expect(onSet).toHaveBeenCalledTimes(2);
	expect(onSet.mock.calls[0]).toEqual(onSet.mock.calls[1]);
});
