import { act, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
	StandaloneV2App,
	type BifrostAppBootstrap,
	type StandaloneV2Module,
} from "./StandaloneV2App";

const orgScopeState = vi.hoisted(() => ({
	scope: {
		type: "global" as "global" | "organization",
		orgId: null as string | null,
	},
}));

const authState = vi.hoisted(() => ({ isPlatformAdmin: false }));

const { mockHostConnect, mockHostDisconnect } = vi.hoisted(() => ({
	mockHostConnect: vi.fn(), mockHostDisconnect: vi.fn(),
}));
vi.mock("@/services/websocket", () => ({
	webSocketService: { connectInBackground: mockHostConnect, disconnect: mockHostDisconnect },
}));

const { mockAuthFetch } = vi.hoisted(() => ({ mockAuthFetch: vi.fn() }));
const { mockPreloadHostedSdkFactory } = vi.hoisted(() => ({
	mockPreloadHostedSdkFactory: vi.fn(),
}));

vi.mock("@/lib/api-client", () => ({
	authFetch: (...args: unknown[]) => mockAuthFetch(...args),
}));

vi.mock("@/lib/app-sdk/hosted-loader", () => ({
	preloadHostedSdkFactory: (...args: unknown[]) =>
		mockPreloadHostedSdkFactory(...args),
}));

vi.mock("@/contexts/AuthContext", () => ({
	useAuth: () => ({ isPlatformAdmin: authState.isPlatformAdmin }),
}));

vi.mock("@/hooks/useOrgScope", () => ({
	useOrgScope: () => ({ scope: orgScopeState.scope }),
}));

vi.mock("@/components/layout/ImpersonationBanner", () => ({
	ImpersonationBanner: () => null,
}));

vi.mock("@/components/connections/PersonalConnections", () => ({
	ConnectionPrompt: ({ connectionId, onConnected }: { connectionId: string; onConnected: () => void }) => (
		<button onClick={onConnected}>{connectionId}</button>
	),
}));

function props(entry: string) {
	return {
		appId: "app-1",
		appSlug: "dash",
		isPreview: false,
		entry: `assets/${entry}.js`,
		css: null as string | null,
		baseUrl: "/api/applications/app-1/dist",
		appOrgId: null as string | null,
		runtimeContract: "mount-v1" as const,
		sdkBindingApiMajor: null as number | null,
	};
}

let appendedScripts: HTMLScriptElement[] = [];
let appendedStylesheets: HTMLLinkElement[] = [];

function moduleScript(entry: string): HTMLScriptElement {
	const script = appendedScripts.find((candidate) =>
		candidate.dataset.bifrostAppEntry?.endsWith(`assets/${entry}.js`),
	);
	if (!script) throw new Error(`No module script found for ${entry}`);
	return script;
}

function stylesheet(name: string): HTMLLinkElement {
	const link = appendedStylesheets.find((candidate) =>
		candidate.href.endsWith(`assets/${name}.css`),
	);
	if (!link) throw new Error(`No stylesheet found for ${name}`);
	return link;
}

function manifest(entry: string, css: string | null = null) {
	return {
		ok: true,
		status: 200,
		json: async () => ({
			entry: `assets/${entry}.js`,
			css: css ? `assets/${css}.css` : null,
			base_url: "/api/applications/app-1/dist",
			app_model: "standalone_v2",
			runtime_contract: "mount-v1",
		}),
	};
}

async function finishModuleLoad(
	entry: string,
	mount: StandaloneV2Module["mount"],
): Promise<HTMLScriptElement> {
	let script!: HTMLScriptElement;
	await waitFor(() => {
		script = moduleScript(entry);
	});
	(window.__BIFROST_APP_MODULES__ ??= new Map()).set(script.src, { mount });
	act(() => script.dispatchEvent(new Event("load")));
	return script;
}

beforeEach(() => {
	appendedScripts = [];
	appendedStylesheets = [];
	localStorage.clear();
	sessionStorage.clear();
	orgScopeState.scope = { type: "global", orgId: null };
	authState.isPlatformAdmin = false;
	delete window.__BIFROST_APP__;
	delete window.__BIFROST_APP_MODULES__;
	mockHostConnect.mockReset();
	mockHostDisconnect.mockReset();
	mockAuthFetch.mockReset();
	mockPreloadHostedSdkFactory.mockReset();
	mockPreloadHostedSdkFactory.mockResolvedValue(undefined);
	vi.spyOn(console, "error").mockImplementation(() => {});
	const appendChild = document.head.appendChild.bind(document.head);
	vi.spyOn(document.head, "appendChild").mockImplementation(
		<T extends Node>(node: T): T => {
			// happy-dom tries to fetch module scripts and immediately dispatches an
			// error. Retain them in-memory so each test controls load completion.
			if (node instanceof HTMLScriptElement) {
				appendedScripts.push(node);
				return node;
			}
			if (node instanceof HTMLLinkElement) {
				appendedStylesheets.push(node);
				return node;
			}
			return appendChild(node) as T;
		},
	);
});

afterEach(() => {
	vi.restoreAllMocks();
	delete window.__BIFROST_APP__;
	delete window.__BIFROST_APP_MODULES__;
});

describe("StandaloneV2App", () => {
	it("groups duplicate SDK requests and keeps other prompts and unsaved App input", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		let bootstrap!: BifrostAppBootstrap;
		const mount = vi.fn((_mountEl: HTMLElement, value: BifrostAppBootstrap) => {
			bootstrap = value;
			return vi.fn();
		});
		render(<StandaloneV2App {...props("connection-prompt")} />);
		await finishModuleLoad("connection-prompt", mount);
		await waitFor(() => expect(mount).toHaveBeenCalledOnce());

		const draft = document.createElement("input");
		mount.mock.calls[0][0].append(draft);
		draft.value = "Unsent request";
		act(() => {
			bootstrap.onConnectionRequired?.({ connectionId: "integration-42", kind: "integration" });
			bootstrap.onConnectionRequired?.({ connectionId: "calendar", kind: "mcp_server" });
			bootstrap.onConnectionRequired?.({ connectionId: "integration-42", kind: "integration" });
		});
		expect(screen.getByRole("dialog")).toHaveTextContent("Connect Your Account");
		act(() => screen.getByRole("button", { name: "integration-42" }).click());
		act(() => screen.getByRole("button", { name: "calendar" }).click());
		expect(screen.queryByRole("dialog")).toBeNull();
		expect(mount).toHaveBeenCalledOnce();
		expect(draft).toBeInTheDocument();
		expect(draft).toHaveValue("Unsent request");
	});

	it("keeps the shared refresh host through rotation and App unmount", async () => {
		localStorage.setItem("bifrost_access_token", "first");
		const mount = vi.fn(() => vi.fn());
		const view = render(<StandaloneV2App {...props("companion-host")} />);
		await finishModuleLoad("companion-host", mount);
		await waitFor(() => expect(mount).toHaveBeenCalledTimes(1));
		expect(mockHostConnect).toHaveBeenCalledTimes(1);
		localStorage.setItem("bifrost_access_token", "refreshed");
		view.rerender(<StandaloneV2App {...props("companion-host")} />);
		expect(mount).toHaveBeenCalledTimes(1);
		expect(mockHostConnect).toHaveBeenCalledTimes(1);
		view.unmount();
		expect(mockHostDisconnect).not.toHaveBeenCalled();
	});

	it.each(["bifrost_embed_token", "bifrost_impersonation_token"])(
		"does not borrow the human refresh host for %s", (key) => {
			localStorage.setItem("bifrost_access_token", "operator");
			(key === "bifrost_embed_token" ? sessionStorage : localStorage).setItem(key, "scoped");
			render(<StandaloneV2App {...props(key)} />);
			expect(mockHostConnect).not.toHaveBeenCalled();
		},
	);

	it("preloads a migrated app's hosted SDK before evaluating its entry", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		let releaseSdk!: () => void;
		mockPreloadHostedSdkFactory.mockReturnValue(
			new Promise<void>((resolve) => {
				releaseSdk = resolve;
			}),
		);
		render(<StandaloneV2App {...props("hosted-sdk")} sdkBindingApiMajor={1} />);

		expect(mockPreloadHostedSdkFactory).toHaveBeenCalledWith(window.location.origin);
		expect(appendedScripts).toHaveLength(0);
		releaseSdk();
		await waitFor(() => expect(moduleScript("hosted-sdk")).toBeDefined());
	});
	it("loads the immutable entry and stylesheet through canonical URLs", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		render(
			<StandaloneV2App {...props("canonical")} css="assets/main.css" />,
		);

		let script!: HTMLScriptElement;
		await waitFor(() => {
			script = moduleScript("canonical");
		});
		expect(script.type).toBe("module");
		expect(script.src).toBe(
			`${window.location.origin}/api/applications/app-1/dist/assets/canonical.js`,
		);
		expect(script.src).not.toMatch(/[?&](m|mode|import)=/);

		const stylesheet = appendedStylesheets[0];
		expect(stylesheet.href).toBe(
			`${window.location.origin}/api/applications/app-1/dist/assets/main.css`,
		);
		expect(stylesheet.href).not.toContain("?");
	});

	it("shows opening status while the standalone bundle is bootstrapping", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		render(<StandaloneV2App {...props("booting")} />);

		expect(
			screen.getByRole("status", { name: "Loading application…" }),
		).toBeInTheDocument();

		await finishModuleLoad(
			"booting",
			vi.fn(() => vi.fn()),
		);
		await waitFor(() =>
			expect(screen.queryByRole("status")).not.toBeInTheDocument(),
		);
	});

	it("passes isolated bootstrap to mount and calls its teardown", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		const teardown = vi.fn();
		const mount = vi.fn(
			(_el: HTMLElement, _boot: BifrostAppBootstrap) => teardown,
		);
		const view = render(
			<StandaloneV2App {...props("bootstrap")} appOrgId="org-42" solutionId="solution-42" />,
		);
		const root = view.getByTestId("solution-v2-app-root");

		await finishModuleLoad("bootstrap", mount);
		await waitFor(() => expect(mount).toHaveBeenCalledTimes(1));
		const [mountEl, bootstrap] = mount.mock.calls[0];
		expect(mountEl).toBe(root);
		expect(bootstrap).toMatchObject({
			token: "tok-1",
			basename: "/apps/dash",
			orgScope: null,
			appId: "app-1",
			solutionId: "solution-42",
		});
		expect(window.__BIFROST_APP__).toBeUndefined();

		view.unmount();
		expect(teardown).toHaveBeenCalledTimes(1);
	});

	it("keeps the app mounted across token rotation and tears it down on logout", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		const teardown = vi.fn();
		const mount = vi.fn<StandaloneV2Module["mount"]>(() => teardown);
		const view = render(<StandaloneV2App {...props("token-rotation")} />);

		await finishModuleLoad("token-rotation", mount);
		await waitFor(() => expect(mount).toHaveBeenCalledTimes(1));
		localStorage.setItem("bifrost_access_token", "tok-2");
		view.rerender(<StandaloneV2App {...props("token-rotation")} />);

		expect(mount).toHaveBeenCalledTimes(1);
		expect(teardown).not.toHaveBeenCalled();

		localStorage.removeItem("bifrost_access_token");
		view.rerender(<StandaloneV2App {...props("token-rotation")} />);

		await waitFor(() => expect(teardown).toHaveBeenCalledTimes(1));
	});

	it("mounts with the serving session and installed scope, not stale realm state", async () => {
		localStorage.setItem("bifrost_access_token", "stale-musick-token");
		sessionStorage.setItem("bifrost_embed_token", "local-serving-token");
		orgScopeState.scope = {
			type: "organization",
			orgId: "stale-musick-org",
		};
		const mount = vi.fn<StandaloneV2Module["mount"]>(() => vi.fn());

		render(
			<StandaloneV2App
				{...props("instance-bound-bootstrap")}
				appOrgId="local-install-org"
			/>,
		);
		await finishModuleLoad("instance-bound-bootstrap", mount);
		await waitFor(() => expect(mount).toHaveBeenCalledTimes(1));

		expect(mount.mock.calls[0][1]).toMatchObject({
			baseUrl: window.location.origin,
			token: "local-serving-token",
			orgScope: "stale-musick-org",
			appId: "app-1",
			basename: "/apps/dash",
		});
	});

	it("runs a platform admin against the App's own organization", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		authState.isPlatformAdmin = true;
		const mount = vi.fn<StandaloneV2Module["mount"]>(() => vi.fn());

		render(<StandaloneV2App {...props("admin-app-org")} appOrgId="client-org" />);
		await finishModuleLoad("admin-app-org", mount);
		await waitFor(() => expect(mount).toHaveBeenCalledTimes(1));

		expect(mount.mock.calls[0][1]).toMatchObject({ orgScope: "client-org" });
	});

	it("runs a platform admin against the selection when the App has no organization", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		authState.isPlatformAdmin = true;
		orgScopeState.scope = { type: "organization", orgId: "selected-org" };
		const mount = vi.fn<StandaloneV2Module["mount"]>(() => vi.fn());

		render(<StandaloneV2App {...props("admin-global-app")} />);
		await finishModuleLoad("admin-global-app", mount);
		await waitFor(() => expect(mount).toHaveBeenCalledTimes(1));

		expect(mount.mock.calls[0][1]).toMatchObject({ orgScope: "selected-org" });
	});

	it("remounts when the parent supplies a newer manifest", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		const firstTeardown = vi.fn();
		const secondTeardown = vi.fn();
		const firstMount = vi.fn<StandaloneV2Module["mount"]>(
			() => firstTeardown,
		);
		const secondMount = vi.fn<StandaloneV2Module["mount"]>(
			() => secondTeardown,
		);
		const { rerender } = render(<StandaloneV2App {...props("first")} />);

		await finishModuleLoad("first", firstMount);
		await waitFor(() => expect(firstMount).toHaveBeenCalledTimes(1));

		rerender(<StandaloneV2App {...props("second")} />);
		await finishModuleLoad("second", secondMount);

		await waitFor(() => expect(secondMount).toHaveBeenCalledTimes(1));
		expect(firstTeardown).toHaveBeenCalledTimes(1);
	});

	it("waits for both the module and stylesheet before mounting", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		const mount = vi.fn<StandaloneV2Module["mount"]>(() => vi.fn());
		render(
			<StandaloneV2App {...props("styled")} css="assets/styled.css" />,
		);

		await finishModuleLoad("styled", mount);
		expect(mount).not.toHaveBeenCalled();

		act(() => stylesheet("styled").dispatchEvent(new Event("load")));
		await waitFor(() => expect(mount).toHaveBeenCalledTimes(1));
	});

	it("recovers a stale JavaScript asset from a fresh manifest without reloading", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		let resolveManifest!: (value: ReturnType<typeof manifest>) => void;
		mockAuthFetch.mockReturnValueOnce(
			new Promise((resolve) => {
				resolveManifest = resolve;
			}),
		);
		const mount = vi.fn<StandaloneV2Module["mount"]>(() => vi.fn());
		render(<StandaloneV2App {...props("stale")} />);

		let stale!: HTMLScriptElement;
		await waitFor(() => {
			stale = moduleScript("stale");
		});
		act(() => stale.dispatchEvent(new Event("error")));
		expect(
			await screen.findByRole("heading", { name: "Application updated" }),
		).toBeInTheDocument();
		expect(
			screen.getByText("Loading the latest version…"),
		).toBeInTheDocument();

		await act(async () => resolveManifest(manifest("fresh")));
		await finishModuleLoad("fresh", mount);
		await waitFor(() => expect(mount).toHaveBeenCalledTimes(1));
		expect(mockAuthFetch).toHaveBeenCalledWith(
			"/api/applications/app-1/bundle-manifest?mode=live",
			expect.objectContaining({ cache: "no-store" }),
		);
	});

	it("recovers a stale stylesheet and mounts only the refreshed bundle", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		mockAuthFetch.mockResolvedValueOnce(manifest("fresh-css", "fresh-css"));
		const oldMount = vi.fn<StandaloneV2Module["mount"]>(() => vi.fn());
		const freshMount = vi.fn<StandaloneV2Module["mount"]>(() => vi.fn());
		render(
			<StandaloneV2App
				{...props("stale-css")}
				css="assets/stale-css.css"
			/>,
		);

		await finishModuleLoad("stale-css", oldMount);
		act(() => stylesheet("stale-css").dispatchEvent(new Event("error")));

		await finishModuleLoad("fresh-css", freshMount);
		act(() => stylesheet("fresh-css").dispatchEvent(new Event("load")));

		await waitFor(() => expect(freshMount).toHaveBeenCalledTimes(1));
		expect(oldMount).not.toHaveBeenCalled();
	});

	it("stops after one manifest refresh when the latest asset is still unavailable", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		mockAuthFetch.mockResolvedValueOnce(manifest("still-stale"));
		render(<StandaloneV2App {...props("still-stale")} />);

		let script!: HTMLScriptElement;
		await waitFor(() => {
			script = moduleScript("still-stale");
		});
		act(() => script.dispatchEvent(new Event("error")));

		expect(
			await screen.findByRole("heading", { name: "Bundle Load Error" }),
		).toBeInTheDocument();
		expect(screen.getByLabelText("Bundle error details")).toHaveTextContent(
			/Failed to load the application entry/i,
		);
		expect(
			screen.getByRole("button", { name: "Reload app" }),
		).toBeInTheDocument();
		expect(mockAuthFetch).toHaveBeenCalledTimes(1);
	});

	it("shows a safe permission message when refreshing stale assets is forbidden", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		mockAuthFetch.mockResolvedValueOnce({
			ok: false,
			status: 403,
			text: async () => '{"detail":"internal deployment metadata"}',
		});
		render(<StandaloneV2App {...props("forbidden-refresh")} />);

		let script!: HTMLScriptElement;
		await waitFor(() => {
			script = moduleScript("forbidden-refresh");
		});
		act(() => script.dispatchEvent(new Event("error")));

		const details = await screen.findByLabelText("Bundle error details");
		expect(details).toHaveTextContent(
			"You do not have permission to open this app.",
		);
		expect(details).not.toHaveTextContent("403");
		expect(details).not.toHaveTextContent("internal deployment metadata");
	});

	it("uses the preview basename when requested", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		const mount = vi.fn<StandaloneV2Module["mount"]>(() => vi.fn());
		render(<StandaloneV2App {...props("preview")} isPreview />);
		await finishModuleLoad("preview", mount);
		await waitFor(() => expect(mount).toHaveBeenCalled());
		expect(mount.mock.calls[0][1].basename).toBe("/apps/dash/preview");
	});

	it("does not load or mount while unauthenticated", async () => {
		render(<StandaloneV2App {...props("unauthenticated")} />);
		expect(
			await screen.findByText(/Not authenticated/i),
		).toBeInTheDocument();
		expect(
			appendedScripts.some((script) =>
				script.src.endsWith("unauthenticated.js"),
			),
		).toBe(false);
	});

	it("does not attach a slow module after its host mount is gone", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		const mount = vi.fn<StandaloneV2Module["mount"]>(() => vi.fn());
		const view = render(<StandaloneV2App {...props("slow")} />);
		let script!: HTMLScriptElement;
		await waitFor(() => {
			script = moduleScript("slow");
		});
		view.unmount();

		(window.__BIFROST_APP_MODULES__ ??= new Map()).set(script.src, {
			mount,
		});
		act(() => script.dispatchEvent(new Event("load")));
		await act(async () => Promise.resolve());
		expect(mount).not.toHaveBeenCalled();
	});

	it("reuses one evaluated module for concurrent mounts with separate roots", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		const teardown = vi.fn();
		const mount = vi.fn<StandaloneV2Module["mount"]>(() => teardown);
		const first = render(
			<StandaloneV2App
				{...props("concurrent")}
				appId="app-A"
				appSlug="aaa"
			/>,
		);
		const second = render(
			<StandaloneV2App
				{...props("concurrent")}
				appId="app-B"
				appSlug="bbb"
			/>,
		);

		await finishModuleLoad("concurrent", mount);
		await waitFor(() => expect(mount).toHaveBeenCalledTimes(2));
		expect(mount.mock.calls[0][0]).not.toBe(mount.mock.calls[1][0]);
		expect(mount.mock.calls.map((call) => call[1].appId)).toEqual([
			"app-A",
			"app-B",
		]);
		expect(
			appendedScripts.filter((script) =>
				script.src.endsWith("concurrent.js"),
			),
		).toHaveLength(1);

		first.unmount();
		second.unmount();
		expect(teardown).toHaveBeenCalledTimes(2);
	});

	it("supports the first mount of a legacy side-effect entry without a query", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		const teardown = vi.fn();
		const view = render(
			<StandaloneV2App
				{...props("legacy-first")}
				runtimeContract={null}
			/>,
		);

		let script!: HTMLScriptElement;
		await waitFor(() => {
			script = appendedScripts.find((candidate) =>
				candidate.dataset.bifrostLegacyAppEntry?.endsWith(
					"assets/legacy-first.js",
				),
			)!;
			expect(script).toBeTruthy();
		});
		expect(script.src).not.toContain("?");
		expect(window.__BIFROST_APP__?.basename).toBe("/apps/dash");
		window.__BIFROST_APP__?.registerUnmount(teardown);
		act(() => script.dispatchEvent(new Event("load")));
		await act(async () => Promise.resolve());

		view.unmount();
		expect(teardown).toHaveBeenCalledTimes(1);
	});

	it("transfers an in-flight legacy load across development StrictMode setup", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		const teardown = vi.fn();
		const view = render(
			<StrictMode>
				<StandaloneV2App
					{...props("legacy-strict")}
					runtimeContract={null}
				/>
			</StrictMode>,
		);

		await waitFor(() => {
			expect(
				appendedScripts.filter((script) =>
					script.src.endsWith("assets/legacy-strict.js"),
				),
			).toHaveLength(1);
		});
		const script = appendedScripts.find((candidate) =>
			candidate.src.endsWith("assets/legacy-strict.js"),
		)!;
		expect(
			document.body.contains(window.__BIFROST_APP__?.mountEl ?? null),
		).toBe(true);
		window.__BIFROST_APP__?.registerUnmount(teardown);
		act(() => script.dispatchEvent(new Event("load")));
		await act(async () => Promise.resolve());

		view.unmount();
		expect(teardown).toHaveBeenCalledTimes(1);
	});

	it("rejects a concurrent mount of the same legacy side-effect entry", async () => {
		localStorage.setItem("bifrost_access_token", "tok-1");
		const first = render(
			<StandaloneV2App
				{...props("legacy-concurrent")}
				runtimeContract={null}
			/>,
		);
		const second = render(
			<StandaloneV2App
				{...props("legacy-concurrent")}
				runtimeContract={null}
			/>,
		);

		const message = await second.findByText(
			/legacy Apps v2 entry cannot be mounted concurrently/i,
		);
		expect(message).toHaveTextContent(/cannot be mounted concurrently/i);
		expect(
			appendedScripts.filter((script) =>
				script.src.endsWith("assets/legacy-concurrent.js"),
			),
		).toHaveLength(1);
		const script = appendedScripts.find((candidate) =>
			candidate.src.endsWith("assets/legacy-concurrent.js"),
		)!;
		act(() => script.dispatchEvent(new Event("load")));
		await act(async () => Promise.resolve());
		first.unmount();
		second.unmount();
	});
});
