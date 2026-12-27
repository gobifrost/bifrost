import { beforeEach, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import { renderWithProviders, screen } from "@/test-utils";
import { useExecutionStreamStore } from "@/stores/executionStreamStore";
import { PackagePanel } from "./PackagePanel";

const { installPackage } = vi.hoisted(() => ({ installPackage: vi.fn() }));

vi.mock("@/hooks/usePackages", () => ({
	installPackage,
	listPackages: vi.fn().mockResolvedValue({ packages: [] }),
	checkUpdates: vi.fn(),
}));

vi.mock("@/services/websocket", () => ({
	webSocketService: {
		connect: vi.fn().mockResolvedValue(undefined),
		isConnected: () => true,
		subscribe: vi.fn(),
		unsubscribe: vi.fn(),
		onPackageProgress: () => () => {},
	},
}));

beforeEach(() => {
	installPackage.mockReset().mockResolvedValue({});
	useExecutionStreamStore.setState({ streams: {} });
});

it("installs the named package at the requested version and clears the form", async () => {
	const { user } = renderWithProviders(<PackagePanel />);
	const name = screen.getByLabelText("Package name");
	const version = screen.getByLabelText("Version (optional)");
	await user.type(name, " requests ");
	await user.type(version, "2.31.0");
	await user.click(screen.getByRole("button", { name: "Install package" }));

	expect(installPackage).toHaveBeenCalledExactlyOnceWith(
		"requests",
		"2.31.0",
	);
	await waitFor(() => expect(name).toHaveValue(""));
	expect(version).toHaveValue("");
	expect(screen.getByRole("status")).toHaveTextContent(
		"Installing packages.",
	);
});

it("installs requirements.txt without touching a half-typed package", async () => {
	const { user } = renderWithProviders(<PackagePanel />);
	const name = screen.getByLabelText("Package name");
	await user.type(name, "requests");
	await user.click(
		screen.getByRole("button", { name: "Install requirements.txt" }),
	);

	expect(installPackage).toHaveBeenCalledOnce();
	expect(installPackage.mock.calls[0]![0]).toBeUndefined();
	expect(await screen.findByRole("status")).toBeVisible();
	expect(name).toHaveValue("requests");
});

it("lets the user try again when the install request fails", async () => {
	vi.spyOn(console, "error").mockImplementation(() => {});
	installPackage.mockRejectedValue(new Error("Synthetic install failure"));
	const { user } = renderWithProviders(<PackagePanel />);
	const name = screen.getByLabelText("Package name");
	await user.type(name, "requests");
	await user.click(screen.getByRole("button", { name: "Install package" }));

	await waitFor(() =>
		expect(
			screen.getByRole("button", { name: "Install package" }),
		).toBeEnabled(),
	);
	expect(name).toHaveValue("requests");
	const [stream] = Object.values(useExecutionStreamStore.getState().streams);
	expect(stream).toMatchObject({
		status: "Failed",
		streamingLogs: [
			expect.objectContaining({
				message:
					"Failed to start installation: Synthetic install failure",
			}),
		],
	});
});
