import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
	getCloudflareCapacity: vi.fn(),
	authorizeCloudflareOAuth: vi.fn(),
	connectCloudflareCapacity: vi.fn(),
	updateCloudflareCapacityRules: vi.fn(),
	onPlatformJobUpdate: vi.fn(),
	observePlatformJob: vi.fn(),
}));

vi.mock("@/services/workerCapacity", () => ({
	authorizeCloudflareOAuth: mocks.authorizeCloudflareOAuth,
	getCloudflareCapacity: (...args: unknown[]) =>
		mocks.getCloudflareCapacity(...args),
	connectCloudflareCapacity: (...args: unknown[]) =>
		mocks.connectCloudflareCapacity(...args),
	updateCloudflareCapacityRules: (...args: unknown[]) =>
		mocks.updateCloudflareCapacityRules(...args),
}));
vi.mock("@/services/websocket", () => ({
	webSocketService: {
		onPlatformJobUpdate: (...args: unknown[]) =>
			mocks.onPlatformJobUpdate(...args),
	},
}));
vi.mock("@/services/platformJobs", () => ({
	observePlatformJob: (...args: unknown[]) =>
		mocks.observePlatformJob(...args),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import {
	CloudflareCapacitySettings,
	CloudflarePlacementSettings,
	useCloudflareCapacitySettings,
} from "./CloudflareCapacitySettings";

const unconfigured = {
	configured: false,
	active: false,
	status: "unconfigured" as const,
	accounts: [],
};

function SettingsFixture() {
	const state = useCloudflareCapacitySettings();
	return (
		<>
			<CloudflareCapacitySettings state={state} />
			<CloudflarePlacementSettings state={state} />
		</>
	);
}

function renderSettings() {
	return render(<SettingsFixture />);
}

describe("CloudflareCapacitySettings", () => {
	beforeEach(() => {
		mocks.authorizeCloudflareOAuth.mockReset();
		mocks.getCloudflareCapacity.mockReset();
		mocks.connectCloudflareCapacity.mockReset();
		mocks.updateCloudflareCapacityRules.mockReset();
		mocks.onPlatformJobUpdate.mockReset();
		mocks.observePlatformJob.mockReset();
		mocks.onPlatformJobUpdate.mockReturnValue(vi.fn());
		mocks.observePlatformJob.mockReturnValue({
			promise: Promise.resolve(undefined),
			cancel: vi.fn(),
		});
		mocks.getCloudflareCapacity.mockResolvedValue(unconfigured);
	});

	it("shows loading before the connection status is available", () => {
		mocks.getCloudflareCapacity.mockReturnValue(new Promise(() => undefined));
		renderSettings();
		expect(screen.getByRole("status")).toHaveTextContent(
			"Loading Cloudflare capacity…",
		);
	});

	it("guides an unconfigured operator to enter a write-only API token", async () => {
		renderSettings();
		expect(await screen.findByText("Not Connected")).toBeVisible();
		expect(screen.getByText(/OAuth requires a public HTTPS URL/)).toBeVisible();
		expect(screen.getByLabelText("Cloudflare API Token")).toHaveAttribute(
			"type",
			"password",
		);
		expect(screen.getByLabelText("Max Cloudflare Workers")).toHaveValue(2);
		expect(
			screen.getByRole("button", { name: "Connect Cloudflare" }),
		).toBeDisabled();
		expect(
			screen.getByRole("combobox", { name: "Agents and Summaries Placement" }),
		).toBeEnabled();
	});

	it("clears the write-only API token after a setup attempt fails", async () => {
		const user = userEvent.setup();
		mocks.connectCloudflareCapacity.mockRejectedValue(
			new Error("Cloudflare could not verify the API token."),
		);
		renderSettings();
		const key = await screen.findByLabelText("Cloudflare API Token");
		await user.type(key, "write-only-secret");
		await user.click(screen.getByRole("button", { name: "Connect Cloudflare" }));

		await waitFor(() => expect(mocks.connectCloudflareCapacity).toHaveBeenCalledWith(
			{ api_key: "write-only-secret", max_workers: 2 },
		));
		await waitFor(() => expect(key).toHaveValue(""));
		expect(screen.getByRole("alert")).toHaveTextContent(
			"Cloudflare could not verify the API token.",
		);
	});

	it("keeps the accepted OAuth setup when the initial status arrives late", async () => {
		let resolveStatus!: (status: typeof unconfigured) => void;
		mocks.getCloudflareCapacity.mockReturnValue(
			new Promise<typeof unconfigured>((resolve) => { resolveStatus = resolve; }),
		);
		const previous = window.location.href;
		window.history.replaceState(null, "", "/settings/kubernetes-executions?code=fixture-code&state=fixture-state");
		mocks.connectCloudflareCapacity.mockResolvedValue({
			job_id: "oauth-job",
			connection: { ...unconfigured, configured: true, status: "provisioning", oauth_available: true },
		});
		try {
			const view = renderSettings();
			await waitFor(() => expect(mocks.connectCloudflareCapacity).toHaveBeenCalledOnce());
			expect(mocks.connectCloudflareCapacity).toHaveBeenCalledWith({
				oauth_code: "fixture-code", oauth_state: "fixture-state",
			});
			expect(window.location.search).toBe("");
			await act(async () => resolveStatus(unconfigured));
			expect(screen.getByText("Setup In Progress", { exact: true })).toBeVisible();
			view.unmount();
		} finally {
			window.history.replaceState(null, "", previous);
		}
	});

	it("shows an account picker only when Cloudflare requires a selection", async () => {
		const user = userEvent.setup();
		mocks.getCloudflareCapacity.mockResolvedValue({
			configured: true,
			active: false,
			status: "account_selection_required" as const,
			accounts: [
				{ id: "a".repeat(32), name: "Northwind" },
				{ id: "b".repeat(32), name: "Contoso" },
			],
		});
		mocks.connectCloudflareCapacity.mockResolvedValue({
			job_id: "job-2",
			connection: { ...unconfigured, configured: true, status: "provisioning" },
		});
		renderSettings();
		await screen.findByLabelText("Cloudflare Account");
		await user.click(screen.getByLabelText("Cloudflare Account"));
		await user.click(screen.getByRole("option", { name: "Contoso" }));
		await user.click(screen.getByRole("button", { name: "Continue Setup" }));

		await waitFor(() =>
			expect(mocks.connectCloudflareCapacity).toHaveBeenCalledWith({
				account_id: "b".repeat(32),
				max_workers: 2,
			}),
		);
	});

	it("offers retry after a failed setup and reloads on demand", async () => {
		const user = userEvent.setup();
		mocks.getCloudflareCapacity.mockResolvedValueOnce({
			configured: true,
			active: false,
			status: "failed" as const,
			accounts: [],
			error: "Cloudflare could not verify the provider.",
		});
		mocks.getCloudflareCapacity.mockResolvedValueOnce(unconfigured);
		renderSettings();
		expect(await screen.findByRole("alert")).toHaveTextContent(
			"Cloudflare could not verify the provider.",
		);
		expect(screen.getByRole("button", { name: "Retry Setup" })).toBeEnabled();
		await user.click(screen.getByRole("button", { name: "Reload Status" }));
		await waitFor(() => expect(screen.getByText("Not Connected")).toBeVisible());
	});

	it("updates the worker limit using saved credentials even with a replacement token entered", async () => {
		const user = userEvent.setup();
		mocks.getCloudflareCapacity.mockResolvedValue({
			...unconfigured,
			configured: true,
			active: true,
			status: "ready",
		});
		mocks.connectCloudflareCapacity.mockRejectedValue(new Error("Setup did not start."));
		renderSettings();
		const token = await screen.findByLabelText("Replace Cloudflare API Token");
		await user.type(token, "replacement-token");
		await user.click(screen.getByRole("button", { name: "Update Workers" }));

		expect(mocks.connectCloudflareCapacity).toHaveBeenCalledWith({ max_workers: 2 });
		expect(await screen.findByRole("alert")).toHaveTextContent("Setup did not start.");
	});

	it("reconnects and replaces the saved OAuth client from the same form", async () => {
		const user = userEvent.setup();
		mocks.getCloudflareCapacity.mockResolvedValue({
			...unconfigured,
			configured: true,
			active: true,
			status: "ready",
			oauth_available: true,
			oauth_client_configured: true,
		});
		mocks.authorizeCloudflareOAuth.mockRejectedValue(new Error("Cloudflare sign-in was refused."));
		renderSettings();
		const signIn = await screen.findByRole("button", { name: "Sign In With Cloudflare" });
		const clientId = screen.getByLabelText("Client ID");
		const secret = screen.getByLabelText("Client Secret");
		await user.click(signIn);
		expect(mocks.authorizeCloudflareOAuth).toHaveBeenLastCalledWith(2, undefined);

		await user.type(clientId, "replacement-client");
		expect(signIn).toBeDisabled();
		await user.type(secret, "replacement-secret");
		await user.click(signIn);
		expect(mocks.authorizeCloudflareOAuth).toHaveBeenLastCalledWith(2, {
			client_id: "replacement-client",
			client_secret: "replacement-secret",
		});
		expect(secret).toHaveValue("");

		await user.click(screen.getByRole("radio", { name: "API Token" }));
		expect(screen.queryByLabelText("Client Secret")).not.toBeInTheDocument();
		expect(screen.getByLabelText("Replace Cloudflare API Token")).toBeVisible();
	});

	it("keeps a changed rule visible when saving it is refused", async () => {
		const user = userEvent.setup();
		mocks.getCloudflareCapacity.mockResolvedValue({
			configured: true,
			active: true,
			status: "ready" as const,
			accounts: [],
			rules: {
				workflows: true,
				agents: true,
				app_builds: true,
				other_jobs: true,
				prefer_kubernetes: false,
			},
		});
		mocks.updateCloudflareCapacityRules.mockRejectedValue(
			new Error("Cloudflare start rules could not be saved."),
		);
		renderSettings();
		const placement = await screen.findByRole("combobox", { name: "Agents and Summaries Placement" });
		placement.focus();
		await user.keyboard("{Enter}");
		await user.click(await screen.findByRole("option", { name: "Kubernetes" }));
		await user.click(screen.getByRole("button", { name: "Save Job Placement" }));

		expect(await screen.findByRole("alert")).toHaveTextContent(
			"Cloudflare start rules could not be saved.",
		);
		expect(placement).toHaveTextContent("Kubernetes");
	});
});
