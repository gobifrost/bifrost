import { render, screen } from "@testing-library/react";
import { afterEach, it, expect, vi } from "vitest";
import { GitHubRegistrationLink } from "./GitHubRegistrationLink";

const setup = {
	setup_id: "fixture",
	purpose: "solution" as const,
	stage: "authorization" as const,
	expires_at: "2020-01-01",
	app_id: 7,
	registration_saved: false,
	allow_workspace_write: false,
	install_url: "https://github.com/apps/example-app/installations/new",
	repositories: [],
	installations: [{ id: 1, account: "different-org" }],
};
afterEach(() => vi.unstubAllGlobals());

it("opens the registration owner's settings, independent of installation accounts", async () => {
	const lookup = vi.fn().mockResolvedValue(
		Response.json({
			id: 7,
			slug: "example-app",
			owner: { type: "Organization", login: "owner-org" },
		}),
	);
	vi.stubGlobal("fetch", lookup);
	render(<GitHubRegistrationLink setup={setup} removal />);
	expect(await screen.findByRole("link")).toHaveAttribute(
		"href",
		"https://github.com/organizations/owner-org/settings/apps/example-app",
	);
	expect(lookup).toHaveBeenCalledWith(
		"https://api.github.com/apps/example-app",
		expect.objectContaining({
			credentials: "omit",
			referrerPolicy: "no-referrer",
		}),
	);
});
it("does not direct deletion to a different registration reusing the slug", async () => {
	vi.stubGlobal(
		"fetch",
		vi.fn().mockResolvedValue(
			Response.json({
				id: 8,
				slug: "example-app",
				owner: { type: "User" },
			}),
		),
	);
	render(<GitHubRegistrationLink setup={setup} removal />);
	expect(await screen.findByRole("link")).toHaveAttribute(
		"href",
		"https://docs.github.com/en/apps/maintaining-github-apps/deleting-a-github-app",
	);
});
it("uses the recorded registration link without contacting GitHub", () => {
	const lookup = vi.fn();
	vi.stubGlobal("fetch", lookup);
	const url = "https://github.com/settings/apps/example-app";
	render(
		<GitHubRegistrationLink setup={{ ...setup, app_settings_url: url }} />,
	);
	expect(screen.getByRole("link")).toHaveAttribute("href", url);
	expect(lookup).not.toHaveBeenCalled();
});

it("links to GitHub’s settings guide when a legacy App owner cannot be verified", async () => {
	vi.stubGlobal(
		"fetch",
		vi.fn().mockResolvedValue(new Response(null, { status: 404 })),
	);
	render(<GitHubRegistrationLink setup={setup} />);
	expect(
		await screen.findByRole("link", {
			name: "How to Find App Settings on GitHub",
		}),
	).toHaveAttribute(
		"href",
		"https://docs.github.com/en/apps/maintaining-github-apps/modifying-a-github-app-registration#navigating-to-your-github-app-settings",
	);
});
