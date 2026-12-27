import { BundledAppShell, prepareAppBundle } from "./BundledAppShell";
/**
 * Component tests for BundledAppShell.
 *
 * The bundled path dynamically imports a runtime URL produced by esbuild,
 * which we can't faithfully stub in happy-dom. The valuable thing we can
 * test at this level is the shell's control flow around the manifest:
 *
 *   - loading skeleton while the manifest fetch is in flight
 *   - manifest fetch failure → full-screen "Bundle Load Error" panel
 *   - migration notice banner surfaces when manifest.migrated=true
 *     (and can be dismissed)
 *
 * The successful-dynamic-import path (real mount, hot-reload subscription)
 * is covered by Playwright since it requires a real bundler output.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, renderWithProviders, screen, waitFor } from "@/test-utils";

const { mockStandaloneV2App } = vi.hoisted(() => ({
	mockStandaloneV2App: vi.fn(),
}));

vi.mock("./StandaloneV2App", () => ({
	StandaloneV2App: (props: Record<string, unknown>) => {
		mockStandaloneV2App(props);
		return <div data-testid="solution-v2-app-root" />;
	},
}));

// -----------------------------------------------------------------------------
// Mocks
// -----------------------------------------------------------------------------

const mockAuthFetch = vi.fn();
vi.mock("@/lib/api-client", () => ({
	authFetch: (...args: unknown[]) => mockAuthFetch(...args),
}));

// WebSocket service subscriptions should never actually fire in tests.
const mockConnectToAppDraft = vi.fn().mockResolvedValue(undefined);
const mockOnAppCodeFileUpdate = vi.fn().mockReturnValue(() => {});
vi.mock("@/services/websocket", () => ({
	webSocketService: {
		connectToAppDraft: (...args: unknown[]) =>
			mockConnectToAppDraft(...args),
		onAppCodeFileUpdate: (...args: unknown[]) =>
			mockOnAppCodeFileUpdate(...args),
	},
}));

// Stub the app-builder store.
vi.mock("@/stores/app-builder.store", () => ({
	useAppBuilderStore: (selector: (state: unknown) => unknown) =>
		selector({ setAppContext: () => {} }),
}));

// -----------------------------------------------------------------------------
// Helpers
// -----------------------------------------------------------------------------

function mockManifestError(status: number, text: string) {
	mockAuthFetch.mockResolvedValueOnce({
		ok: false,
		status,
		text: async () => text,
		json: async () => ({}),
	});
}

function mockManifestOk(
	overrides: Partial<{
		entry: string;
		css: string | null;
		base_url: string;
		mode: "preview" | "live";
		dependencies: Record<string, string>;
		migrated: boolean;
		app_model: string;
		runtime_contract: "mount-v1" | null;
		sdk_binding_api_major: number | null;
	}> = {},
) {
	mockAuthFetch.mockResolvedValueOnce({
		ok: true,
		text: async () => "",
		json: async () => ({
			entry: "entry.js",
			css: null,
			base_url: "/api/applications/app-1/bundle-asset",
			mode: "preview",
			dependencies: {},
			migrated: false,
			app_model: "inline_v1",
			...overrides,
		}),
	});
}

beforeEach(() => {
	mockAuthFetch.mockReset();
	mockConnectToAppDraft.mockClear();
	mockOnAppCodeFileUpdate.mockClear();
	mockStandaloneV2App.mockClear();
	localStorage.clear();
});

afterEach(() => {
	vi.restoreAllMocks();
	// Clean any import maps a prior test installed.
	document
		.querySelectorAll("script[data-bifrost-import-map]")
		.forEach((el) => el.remove());
});

async function renderShell({
	isPreview = true,
	appName,
	appLogo,
}: {
	isPreview?: boolean;
	appName?: string | null;
	appLogo?: string | null;
} = {}) {

	return renderWithProviders(
		<BundledAppShell
			appId="app-1"
			appSlug="my-app"
			isPreview={isPreview}
			appName={appName}
			appLogo={appLogo}
		/>,
	);
}

// -----------------------------------------------------------------------------
// Tests
// -----------------------------------------------------------------------------

describe("BundledAppShell — loading", () => {
	it("shows the loading skeleton while the manifest fetch is pending", async () => {
		let resolveFetch: (v: Response) => void = () => {};
		mockAuthFetch.mockImplementationOnce(
			() =>
				new Promise<Response>((resolve) => {
					resolveFetch = resolve;
				}),
		);

		await renderShell({
			appName: "Dispatch Board",
			appLogo: "data:image/svg+xml,%3Csvg%3E%3C/svg%3E",
		});

		expect(screen.getByRole("status")).toHaveAccessibleName(
			"Opening Dispatch Board…",
		);
		expect(screen.getByText("Dispatch Board")).toBeInTheDocument();

		// Clean up the hanging promise so the test doesn't leak.
		resolveFetch({
			ok: true,
			text: async () => "",
			json: async () => ({
				entry: "entry.js",
				css: null,
				base_url: "/api/applications/app-1/bundle-asset",
				mode: "preview",
				dependencies: {},
			}),
		} as Response);
	});
});

describe("BundledAppShell — error path", () => {
	it.each([
		[401, "Sign in again to open this app."],
		[403, "You do not have permission to open this app."],
		[404, "This app is unavailable."],
		[500, "The app could not be loaded. Please try again."],
	])(
		"shows a safe message for a %i manifest response",
		async (status, expectedMessage) => {
			// Silence the expected console.error from the failed dynamic import.
			vi.spyOn(console, "error").mockImplementation(() => {});
			mockManifestError(
				status,
				'{"detail":"internal deployment metadata"}',
			);

			await renderShell();

			expect(
				await screen.findByText(/bundle load error/i),
			).toBeInTheDocument();
			expect(
				screen.getByLabelText("Bundle error details"),
			).toHaveTextContent(expectedMessage);
			expect(
				screen.queryByText(/internal deployment metadata/i),
			).not.toBeInTheDocument();
			expect(
				screen.queryByText(new RegExp(`\\b${status}\\b`)),
			).not.toBeInTheDocument();
		},
	);

	it("does not expose a manifest response body while preparing a bundle", async () => {
		mockManifestError(403, '{"detail":"internal deployment metadata"}');

		await expect(
			prepareAppBundle({ appId: "prepared-forbidden", isPreview: false }),
		).rejects.toThrow("You do not have permission to open this app.");
	});
});

describe("BundledAppShell — user dependencies", () => {
	const importShim = vi.fn();

	beforeEach(() => {
		importShim.mockReset().mockResolvedValue({
			default: () => <p>Margin report</p>,
		});
		vi.stubGlobal("importShim", importShim);
	});

	afterEach(() => {
		vi.unstubAllGlobals();
		document
			.querySelectorAll('script[type="importmap-shim"]')
			.forEach((el) => el.remove());
	});

	function registeredImports(): Record<string, string> {
		const script = document.querySelector('script[type="importmap-shim"]');
		return JSON.parse(script?.textContent ?? "{}").imports;
	}

	it("mounts the app through es-module-shims with its dependencies mapped", async () => {
		mockManifestOk({ dependencies: { recharts: "2.15.0" } });

		await renderShell();

		expect(await screen.findByText("Margin report")).toBeInTheDocument();
		expect(importShim).toHaveBeenCalledWith(
			"/api/applications/app-1/bundle-asset/entry.js?mode=draft",
		);
		expect(registeredImports()).toMatchObject({
			react: "/__bifrost_modules/react.js",
			recharts: expect.stringContaining("https://esm.sh/recharts@2.15.0"),
		});
	});

	it("prepares the app through the same path", async () => {
		mockManifestOk({ dependencies: { dayjs: "1.11.0" } });

		await prepareAppBundle({ appId: "prepared-deps", isPreview: false });

		expect(importShim).toHaveBeenCalledWith(
			"/api/applications/app-1/bundle-asset/entry.js?mode=live",
		);
		expect(registeredImports().dayjs).toContain(
			"https://esm.sh/dayjs@1.11.0",
		);
	});
});

describe("BundledAppShell — websocket subscription", () => {
	it("subscribes to the app-draft channel after a successful manifest load", async () => {
		// The dynamic import() of the entry URL will reject in happy-dom,
		// which puts the shell into the load-error state — but the subscribe
		// call happens in a sibling IIFE that doesn't depend on that. We
		// verify it fires so the hot-reload surface is wired.
		vi.spyOn(console, "error").mockImplementation(() => {});
		mockManifestOk();

		await renderShell();

		await waitFor(() =>
			expect(mockConnectToAppDraft).toHaveBeenCalledWith("app-1"),
		);
		expect(mockOnAppCodeFileUpdate).toHaveBeenCalled();
	});

	it("does not subscribe to draft rebuilds in live mode", async () => {
		vi.spyOn(console, "error").mockImplementation(() => {});
		mockManifestOk({ mode: "live" });

		await renderShell({ isPreview: false });

		await waitFor(() =>
			expect(mockAuthFetch).toHaveBeenCalledWith(
				"/api/applications/app-1/bundle-manifest?mode=live",
				expect.any(Object),
			),
		);
		expect(mockConnectToAppDraft).not.toHaveBeenCalled();
		expect(mockOnAppCodeFileUpdate).not.toHaveBeenCalled();
	});
});

describe("BundledAppShell — app_model render branch", () => {
	it("uses a route-prepared bundle without fetching its manifest again", async () => {
		mockManifestOk({
			app_model: "standalone_v2",
			entry: "assets/main-prepared.js",
			base_url: "/api/applications/app-prepared/dist",
			runtime_contract: "mount-v1",
			sdk_binding_api_major: 1,
		});
		const { BundledAppShell, prepareAppBundle } =
			await import("./BundledAppShell");
		const preparation = prepareAppBundle({
			appId: "app-prepared",
			isPreview: false,
		});
		await waitFor(() => {
			const preload = document.querySelector('link[rel="modulepreload"]');
			expect(preload).not.toBeNull();
			fireEvent.load(preload!);
		});
		await preparation;

		renderWithProviders(
			<BundledAppShell
				appId="app-prepared"
				appSlug="prepared"
				solutionId="solution-prepared"
				isPreview={false}
			/>,
		);

		expect(
			await screen.findByTestId("solution-v2-app-root"),
		).toBeInTheDocument();
		expect(mockAuthFetch).toHaveBeenCalledTimes(1);
		expect(mockStandaloneV2App).toHaveBeenCalledWith(
			expect.objectContaining({
				solutionId: "solution-prepared",
				sdkBindingApiMajor: 1,
			}),
		);
	});

	it("mounts the standalone v2 app same-document (no iframe) and injects auth", async () => {
		mockManifestOk({
			app_model: "standalone_v2",
			entry: "assets/main-abc.js",
			base_url: "/api/applications/app-1/dist",
			runtime_contract: "mount-v1",
			sdk_binding_api_major: 1,
		});
		// The host token the shell injects for the app.
		localStorage.setItem("bifrost_access_token", "tok-xyz");

		await renderShell();

		// v2 → same-document container (its own createRoot/router/SDK); NO iframe
		// (the iframe never updated the URL, breaking deep-links — P1-b/G7).
		const root = await screen.findByTestId("solution-v2-app-root");
		expect(root).toBeInTheDocument();
		expect(root.querySelector("iframe")).toBeNull();

		await waitFor(() => expect(mockStandaloneV2App).toHaveBeenCalled());
		expect(mockStandaloneV2App).toHaveBeenCalledWith(
			expect.objectContaining({
				appId: "app-1",
				appSlug: "my-app",
				entry: "assets/main-abc.js",
				runtimeContract: "mount-v1",
				sdkBindingApiMajor: 1,
			}),
		);

		// v2 is deploy-driven, not hot-reload — no draft subscription.
		expect(mockConnectToAppDraft).not.toHaveBeenCalled();
	});

	it("drops the v2 mount when navigating to an inline_v1 app in the same shell", async () => {
		vi.spyOn(console, "error").mockImplementation(() => {});
		localStorage.setItem("bifrost_access_token", "tok-xyz");


		// First app: standalone_v2 → same-document container.
		mockManifestOk({
			app_model: "standalone_v2",
			entry: "assets/main-abc.js",
			base_url: "/api/applications/app-v2/dist",
		});
		const { rerender } = renderWithProviders(
			<BundledAppShell appId="app-v2" appSlug="v2" isPreview />,
		);
		expect(
			await screen.findByTestId("solution-v2-app-root"),
		).toBeInTheDocument();

		// Navigate to a different, inline_v1 app: the v2 container must go away
		// (the shell re-fetches and resets the model). The inline dynamic import
		// rejects in happy-dom, but the model reset happens before that.
		mockManifestOk({ app_model: "inline_v1" });
		rerender(<BundledAppShell appId="app-v1" appSlug="v1" isPreview />);
		await waitFor(() =>
			expect(screen.queryByTestId("solution-v2-app-root")).toBeNull(),
		);
	});

	it("does not render a v2 app with the new appId while the new manifest is still pending (Codex #10)", async () => {
		vi.spyOn(console, "error").mockImplementation(() => {});
		localStorage.setItem("bifrost_access_token", "tok-xyz");


		// App A: standalone_v2, resolves immediately.
		mockManifestOk({
			app_model: "standalone_v2",
			entry: "assets/A-entry.js",
			base_url: "/api/applications/app-A/dist",
		});
		const { rerender } = renderWithProviders(
			<BundledAppShell appId="app-A" appSlug="aaa" isPreview />,
		);
		await screen.findByTestId("solution-v2-app-root");
		await waitFor(() =>
			expect(mockStandaloneV2App).toHaveBeenCalledWith(
				expect.objectContaining({ entry: "assets/A-entry.js" }),
			),
		);

		// Navigate to app B; B's manifest fetch is PENDING (never resolves here).
		mockAuthFetch.mockImplementationOnce(
			() => new Promise<Response>(() => {}),
		);
		rerender(<BundledAppShell appId="app-B" appSlug="bbb" isPreview />);

		// During the pending window the stale A v2 mount must be cleared — NOT
		// rendered with B's appId + A's entry. (No mixed-identity mount.)
		await waitFor(() =>
			expect(screen.queryByTestId("solution-v2-app-root")).toBeNull(),
		);
	});

	it("uses the inline path for inline_v1 (regression) and subscribes to drafts", async () => {
		vi.spyOn(console, "error").mockImplementation(() => {});
		mockManifestOk({ app_model: "inline_v1" });

		await renderShell();

		// No standalone container for v1.
		expect(screen.queryByTestId("solution-v2-app-root")).toBeNull();
		// v1 inline path still subscribes to draft rebuilds (unchanged).
		await waitFor(() =>
			expect(mockConnectToAppDraft).toHaveBeenCalledWith("app-1"),
		);
	});
});
