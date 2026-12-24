import { beforeEach, expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import userEvent from "@testing-library/user-event";
import { act, waitFor } from "@testing-library/react";
import { getSolutionGitSources } from "@/services/solutions";
import { listGitHubRefs } from "@/services/githubGitApp";
import {
	SolutionGitSourcePicker,
	SolutionGitReferencePicker,
	PrivateSolutionRepositoryFields,
} from "./SolutionGitSourcePicker";

vi.mock("@/services/solutions", () => ({ getSolutionGitSources: vi.fn() }));
vi.mock("@/services/githubGitApp", () => ({ listGitHubRefs: vi.fn() }));
beforeEach(() => vi.resetAllMocks());

it("keeps Home and Global source inventories in separate cache entries", async () => {
	vi.mocked(getSolutionGitSources).mockImplementation(async (scope) => ({
		sources: [
			{
				id: scope === undefined ? "home" : "global",
				app_name: scope === undefined ? "Home" : "Global",
				installation_id: 7,
				organization_id: scope ?? null,
				enabled: true,
				can_write: false,
				uses_installation_access: false,
				workspace_bound: false,
				auth_kind: "app" as const,
				webhook_enabled: false,
				repositories: [
					{
						id: 9,
						full_name: "acme/private",
						private: true,
						default_branch: "main",
					},
				],
			},
		],
	}));
	const props = { sourceId: null, repoUrl: "", onChange: vi.fn() };
	const view = renderWithProviders(
		<SolutionGitSourcePicker {...props} organizationId={undefined} />,
	);
	const user = userEvent.setup();
	await waitFor(() =>
		expect(getSolutionGitSources).toHaveBeenCalledWith(undefined),
	);
	await user.click(screen.getByRole("combobox", { name: "Connection" }));
	await screen.findByRole("option", { name: /Home/ });
	await user.keyboard("{Escape}");
	view.rerender(<SolutionGitSourcePicker {...props} organizationId={null} />);
	await waitFor(() =>
		expect(getSolutionGitSources).toHaveBeenCalledWith(null),
	);
	await user.click(screen.getByRole("combobox", { name: "Connection" }));
	await screen.findByRole("option", { name: /Global/ });
	expect(
		screen.queryByRole("option", { name: /Home/ }),
	).not.toBeInTheDocument();
	expect(getSolutionGitSources).toHaveBeenCalledWith(undefined);
	expect(getSolutionGitSources).toHaveBeenCalledWith(null);
});

it("lists only enabled sources for the exact target and selects a pinned repository", async () => {
	vi.mocked(getSolutionGitSources).mockResolvedValue({
		sources: [
			{
				id: "source",
				app_name: "App",
				installation_id: 7,
				organization_id: "org",
				enabled: true,
				can_write: false,
				uses_installation_access: false,
				workspace_bound: false,
				auth_kind: "app" as const,
				webhook_enabled: false,
				repositories: [
					{
						id: 9,
						full_name: "acme/private",
						private: true,
						default_branch: "release",
					},
				],
			},
		],
	});
	const change = vi.fn();
	const view = renderWithProviders(
		<SolutionGitSourcePicker
			organizationId="org"
			sourceId={null}
			repoUrl=""
			onChange={change}
		/>,
	);
	await waitFor(() =>
		expect(getSolutionGitSources).toHaveBeenCalledWith("org"),
	);
	const user = userEvent.setup();
	await user.click(screen.getByRole("combobox", { name: "Connection" }));
	await user.click(await screen.findByRole("option", { name: /^App/ }));
	view.rerender(
		<SolutionGitSourcePicker
			organizationId="org"
			sourceId="source"
			repoUrl=""
			onChange={change}
		/>,
	);
	await user.click(screen.getByRole("combobox", { name: "Repository" }));
	await user.click(
		await screen.findByRole("option", { name: /^acme\/private/ }),
	);
	expect(getSolutionGitSources).toHaveBeenCalledWith("org");
	expect(change).toHaveBeenCalledWith(
		"source",
		"https://github.com/acme/private",
		"release",
	);
});

it("requires a named connection before presenting its authorized repositories", async () => {
	vi.mocked(getSolutionGitSources).mockResolvedValue({
		sources: [
			{
				id: "source",
				app_name: "Acme GitHub App",
				installation_id: 7,
				organization_id: "org",
				enabled: true,
				can_write: false,
				uses_installation_access: false,
				workspace_bound: false,
				auth_kind: "app" as const,
				webhook_enabled: false,
				repositories: [
					{
						id: 9,
						full_name: "acme/private",
						private: true,
						default_branch: "release",
					},
				],
			},
		],
	});
	const change = vi.fn();
	const view = renderWithProviders(
		<SolutionGitSourcePicker
			organizationId="org"
			sourceId={null}
			repoUrl=""
			onChange={change}
		/>,
	);

	expect(
		await screen.findByRole("combobox", { name: "Connection" }),
	).toHaveTextContent("Public Repository");
	expect(
		screen.queryByRole("combobox", { name: "Repository" }),
	).not.toBeInTheDocument();

	const user = userEvent.setup();
	await waitFor(() =>
		expect(getSolutionGitSources).toHaveBeenCalledWith("org"),
	);
	await user.click(screen.getByRole("combobox", { name: "Connection" }));
	await user.click(
		await screen.findByRole("option", { name: /^Acme GitHub App/ }),
	);
	view.rerender(
		<SolutionGitSourcePicker
			organizationId="org"
			sourceId="source"
			repoUrl=""
			onChange={change}
		/>,
	);

	await user.click(screen.getByRole("combobox", { name: "Repository" }));
	await user.click(
		await screen.findByRole("option", { name: /^acme\/private/ }),
	);
	expect(change).toHaveBeenCalledWith(
		"source",
		"https://github.com/acme/private",
		"release",
	);
});

it("keeps an unavailable binding selected without silently switching to public", async () => {
	vi.mocked(getSolutionGitSources).mockResolvedValue({ sources: [] });
	const change = vi.fn();
	renderWithProviders(
		<SolutionGitSourcePicker
			organizationId={null}
			sourceId="missing"
			repoUrl="https://github.com/acme/private"
			onChange={change}
		/>,
	);
	expect(await screen.findByRole("alert")).toHaveTextContent("unavailable");
	expect(screen.getByRole("combobox")).toHaveTextContent(
		"Choose public or a connection",
	);
	expect(change).not.toHaveBeenCalled();
});

it("does not mark a newly selected connection unavailable before its repository is chosen", async () => {
	vi.mocked(getSolutionGitSources).mockResolvedValue({
		sources: [
			{
				id: "source",
				name: "Acme Connection",
				app_name: "Acme GitHub App",
				installation_id: 7,
				organization_id: "org",
				enabled: true,
				can_write: false,
				uses_installation_access: false,
				workspace_bound: false,
				auth_kind: "app" as const,
				webhook_enabled: false,
				repositories: [],
			},
		],
	});
	renderWithProviders(
		<SolutionGitSourcePicker
			organizationId="org"
			sourceId="source"
			repoUrl=""
			onChange={vi.fn()}
		/>,
	);

	expect(
		await screen.findByRole("combobox", { name: "Repository" }),
	).toBeInTheDocument();
	expect(screen.queryByRole("alert")).not.toBeInTheDocument();
	expect(
		screen.queryByRole("link", { name: "Set up a GitHub connection" }),
	).not.toBeInTheDocument();
});

it("keeps private coordinates in the connection picker and disconnects explicitly", async () => {
	const disconnect = vi.fn();
	renderWithProviders(
		<PrivateSolutionRepositoryFields
			repoUrl="https://github.com/acme/private"
			subpath="pkg"
			gitRef="main"
			gitTracking="branch"
			gitAutoDeploy="off"
			webhookEnabled={false}
			onTrackingChange={vi.fn()}
			onAutoDeployChange={vi.fn()}
			onSubpathChange={vi.fn()}
			onRefChange={vi.fn()}
			onDisconnect={disconnect}
		/>,
	);
	expect(screen.queryByLabelText("Repository URL")).not.toBeInTheDocument();
	await userEvent
		.setup()
		.click(screen.getByRole("button", { name: "Disconnect Git" }));
	expect(disconnect).toHaveBeenCalledOnce();
});

it("offers tags and releases alongside manual entry", async () => {
	vi.mocked(listGitHubRefs).mockResolvedValue({
		repository: "acme/private",
		latest_release: "v1.0.0",
		branches: [{ name: "main", value: "main", protected: false }],
		tags: [{ name: "v1.2.2", value: "v1.2.2" }],
		releases: [
			{
				name: "Release 1.2.3",
				tag_name: "v1.2.3",
				value: "v1.2.3",
				prerelease: false,
				draft: false,
			},
		],
	});
	const change = vi.fn();
	renderWithProviders(
		<SolutionGitReferencePicker
			repoUrl="https://github.com/acme/private"
			organizationId="org"
			sourceId="source"
			gitRef=""
			gitTracking="ref"
			gitAutoDeploy="off"
			onTrackingChange={vi.fn()}
			onAutoDeployChange={vi.fn()}
			onChange={change}
		/>,
	);

	const user = userEvent.setup();
	await user.click(screen.getByRole("combobox", { name: "Release or Tag" }));
	await waitFor(() => expect(listGitHubRefs).toHaveBeenCalled());
	await act(async () => {
		await vi.mocked(listGitHubRefs).mock.results[0]?.value;
	});
	await screen.findByRole("option", { name: /^Tag: v1.2.2/ });
	expect(
		screen.getByRole("option", { name: /^Tag: v1.2.2/ }),
	).toBeInTheDocument();
	expect(
		screen.getByRole("option", { name: /^Release: Release 1.2.3/ }),
	).toBeInTheDocument();
	expect(
		screen.getByRole("option", { name: /Tag: v1.2.3/ }),
	).toBeInTheDocument();
	await user.click(screen.getByRole("option", { name: /^Tag: v1.2.2/ }));
	expect(change).toHaveBeenCalledWith("v1.2.2");
	expect(listGitHubRefs).toHaveBeenCalledWith(
		"https://github.com/acme/private",
		"org",
		"source",
	);
	await user.click(screen.getByRole("combobox", { name: "Release or Tag" }));
	await user.click(
		screen.getByRole("option", { name: "Enter a Reference Manually" }),
	);
	expect(screen.getByLabelText("Git Reference")).toBeInTheDocument();
});

it("offers latest stable release tracking and opt-in automatic deployments", async () => {
	vi.mocked(listGitHubRefs).mockResolvedValue({
		repository: "acme/private",
		latest_release: "v1.0.0",
		branches: [
			{ name: "main", value: "main", protected: false },
			{ name: "production", value: "production", protected: false },
		],
		tags: [
			{ name: "v1.0.0", value: "v1.0.0" },
			{ name: "v2.0.0-beta", value: "v2.0.0-beta" },
		],
		releases: [
			{
				name: "Beta v2.0.0",
				tag_name: "v2.0.0-beta",
				value: "v2.0.0-beta",
				prerelease: true,
				draft: false,
			},
			{
				name: "Stable v1.0.0",
				tag_name: "v1.0.0",
				value: "v1.0.0",
				prerelease: false,
				draft: false,
			},
		],
	});
	const onTrackingChange = vi.fn();
	const onAutoDeployChange = vi.fn();
	const view = renderWithProviders(
		<SolutionGitReferencePicker
			repoUrl="https://github.com/acme/private"
			organizationId="org"
			sourceId="source"
			gitRef="main"
			onChange={vi.fn()}
			{...{
				gitTracking: "branch",
				gitAutoDeploy: "off",
				webhookEnabled: true,
				onTrackingChange,
				onAutoDeployChange,
			}}
		/>,
	);

	const user = userEvent.setup();
	await user.click(screen.getByRole("combobox", { name: "Deploy From" }));
	await waitFor(() => expect(listGitHubRefs).toHaveBeenCalled());
	await screen.findByRole("option", {
		name: /Latest Stable Release.*v1\.0\.0/i,
	});
	await user.click(
		screen.getByRole("option", { name: /Latest Stable Release/i }),
	);
	expect(onTrackingChange).toHaveBeenCalledWith("latest_release");
	expect(
		screen.getByRole("switch", { name: "Automatic Deployments" }),
	).not.toBeChecked();
	await user.click(
		screen.getByRole("switch", { name: "Automatic Deployments" }),
	);
	expect(onAutoDeployChange).toHaveBeenCalledWith("webhook");

	view.rerender(
		<SolutionGitReferencePicker
			repoUrl="https://github.com/acme/private"
			organizationId="org"
			sourceId="source"
			gitRef=""
			gitTracking="branch"
			gitAutoDeploy="off"
			webhookEnabled={true}
			onChange={vi.fn()}
			onTrackingChange={onTrackingChange}
			onAutoDeployChange={onAutoDeployChange}
		/>,
	);
	await user.click(screen.getByRole("combobox", { name: "Branch" }));
	expect(
		screen.getByRole("option", { name: "Branch: production" }),
	).toBeInTheDocument();

	view.rerender(
		<SolutionGitReferencePicker
			repoUrl="https://github.com/acme/private"
			organizationId="org"
			sourceId="source"
			gitRef=""
			gitTracking="ref"
			gitAutoDeploy="off"
			webhookEnabled={true}
			onChange={vi.fn()}
			onTrackingChange={onTrackingChange}
			onAutoDeployChange={onAutoDeployChange}
		/>,
	);
	await user.click(screen.getByRole("combobox", { name: "Release or Tag" }));
	expect(
		screen.queryByRole("option", { name: /Beta v2\.0\.0/i }),
	).not.toBeInTheDocument();
	expect(
		screen.queryByRole("option", { name: /v2\.0\.0-beta/i }),
	).not.toBeInTheDocument();
});

it("shows a selected default ref before the reference list is loaded", () => {
	const view = renderWithProviders(
		<SolutionGitReferencePicker
			repoUrl="https://github.com/acme/private"
			organizationId={null}
			sourceId="source"
			gitRef=""
			gitTracking="branch"
			gitAutoDeploy="off"
			onTrackingChange={vi.fn()}
			onAutoDeployChange={vi.fn()}
			onChange={vi.fn()}
		/>,
	);
	view.rerender(
		<SolutionGitReferencePicker
			repoUrl="https://github.com/acme/private"
			organizationId={null}
			sourceId="source"
			gitRef="main"
			gitTracking="branch"
			gitAutoDeploy="off"
			onTrackingChange={vi.fn()}
			onAutoDeployChange={vi.fn()}
			onChange={vi.fn()}
		/>,
	);
	expect(screen.getByRole("combobox", { name: "Branch" })).toHaveTextContent(
		"Branch: main",
	);
});
