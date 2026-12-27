import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { GitHubTokenSwitch } from "./GitHubTokenSwitch";

it("links each label to its own switch when both setup forms are mounted", async () => {
	const workspace = vi.fn();
	const connection = vi.fn();
	render(
		<>
			<GitHubTokenSwitch checked disabled onCheckedChange={workspace}>
				Workspace help
			</GitHubTokenSwitch>
			<GitHubTokenSwitch
				checked={false}
				disabled={false}
				onCheckedChange={connection}
			>
				Connection help
			</GitHubTokenSwitch>
		</>,
	);
	const user = userEvent.setup();
	const labels = screen.getAllByText("Use a Personal Access Token");
	await user.click(labels[0]);
	await user.click(labels[1]);
	expect(workspace).not.toHaveBeenCalled();
	expect(connection).toHaveBeenCalledWith(true);
});
