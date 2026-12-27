import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
	act,
	fireEvent,
	screen,
	waitFor,
	within,
} from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router-dom";
import { NeedsReauthCard } from "@/components/chat/NeedsReauthCard";
import type { components } from "@/lib/v1";
import { renderWithProviders } from "@/test-utils";
import {
	ConnectionLink,
	ConnectionGate,
	ConnectionPrompt,
	MyConnections,
	PersonalCallback,
} from "./PersonalConnections";

const mocks = vi.hoisted(() => ({
	query: vi.fn(),
	post: vi.fn(),
	remove: vi.fn(),
	disconnected: vi.fn(),
}));
vi.mock("sonner", () => ({ toast: { success: mocks.disconnected } }));
vi.mock("@/lib/api-client", () => ({
	$api: { useQuery: mocks.query },
	apiClient: { POST: mocks.post, DELETE: mocks.remove },
}));

vi.mock("@/contexts/OrgScopeContext", () => ({
	useOrgScope: () => ({
		applicationName: "Bifrost",
		brandingLoaded: true,
		logoLoaded: true,
	}),
}));

type Service = components["schemas"]["MCPPersonalConnection"];
const service: Service = {
	logo_url: null,
	connection_id: "mcp",
	server_id: "calendar-template",
	inherited_connection_ids: [],
	requested_scopes: ["calendar.read"],
	connection_name: "Calendar",
	organization_id: "org",
	organization_name: "Development",
	status: "not_connected",
	fields: [
		{
			key: "tenant",
			label: "Tenant ID",
			managed: true,
			source: "mapping",
			has_value: true,
		},
	],
};
const integration = {
	integration_id: "int",
	definition_id: "int",
	connection_name: "Calendar",
	instance_key: "default",
	status: "not_connected",
	fields: [
		{
			key: "workspace",
			label: "Workspace",
			managed: false,
			source: "missing",
			has_value: false,
		},
	],
};
const refreshMcp = vi.fn(),
	refreshIntegration = vi.fn();
function setup(
	server: Service | Service[] = service,
	cachedError = false,
	app = integration,
) {
	mocks.query.mockImplementation((_: string, url: string) =>
		url.includes("mcp-connections")
			? {
					data: Array.isArray(server) ? server : [server],
					refetch: refreshMcp,
					isError: cachedError,
				}
			: { data: [app], refetch: refreshIntegration },
	);
}
function fakePopup() {
	const win = {
		location: { replace: vi.fn() },
		closed: false,
		close: vi.fn(),
	};
	vi.spyOn(window, "open").mockReturnValue(win as unknown as Window);
	mocks.post.mockResolvedValue({
		data: { authorization_url: "https://id.example.test/login" },
	});
	return win;
}
beforeEach(() => {
	vi.clearAllMocks();
	refreshIntegration.mockResolvedValue({ data: [integration] });
	refreshMcp.mockResolvedValue({ data: [service] });
	setup();
});
afterEach(() => {
	vi.restoreAllMocks();
});

describe("personal connections", () => {
	it("groups MCP choices by template, retains the selected account, and disconnects that account", async () => {
		const personal = {
			...service,
			connection_id: "personal-calendar",
			organization_id: null,
			organization_name: null,
			status: "connected" as const,
			inherited_connection_ids: ["legacy-personal-calendar"],
		};
		const development = {
			...service,
			connection_id: "development-calendar",
			organization_name: "Development",
			status: "connected" as const,
			inherited_connection_ids: ["legacy-development-calendar"],
		};
		setup([personal, development]);
		refreshMcp.mockResolvedValue({ data: [personal, development] });
		mocks.remove.mockResolvedValue({ response: { ok: true } });
		const { user, rerender } = renderWithProviders(<MyConnections />);

		expect(screen.getAllByRole("group", { name: "Calendar" })).toHaveLength(
			2,
		);
		const account = screen.getByRole("combobox", {
			name: "Account for Calendar",
		});
		expect(account).toHaveTextContent("Personal");
		setup([{ ...personal, status: "not_connected" }, development]);
		rerender(<MyConnections />);
		expect(account).toHaveTextContent("Personal");
		await user.click(account);
		await user.click(screen.getByRole("option", { name: "Development" }));
		expect(
			screen.getByRole("combobox", { name: "Account for Calendar" }),
		).toHaveTextContent("Development");

		await user.click(screen.getByRole("button", { name: "Refresh" }));
		rerender(<MyConnections />);
		expect(
			screen.getByRole("combobox", { name: "Account for Calendar" }),
		).toHaveTextContent("Development");
		await user.click(screen.getByRole("button", { name: "Disconnect" }));
		expect(mocks.remove).toHaveBeenCalledWith(
			"/api/me/mcp-connections/{connection_id}",
			{ params: { path: { connection_id: "development-calendar" } } },
		);
	});

	it("prefers a connected MCP account when no account has been selected", () => {
		setup([
			{
				...service,
				connection_id: "personal-calendar",
				organization_id: null,
				organization_name: null,
				status: "not_connected",
			},
			{
				...service,
				connection_id: "development-calendar",
				organization_name: "Development",
				status: "connected",
			},
		]);
		renderWithProviders(<MyConnections />);

		expect(
			screen.getByRole("combobox", { name: "Account for Calendar" }),
		).toHaveTextContent("Development");
	});

	it("targets a canonical MCP choice through an inherited deep-link ID without locking its selector", async () => {
		setup([
			{
				...service,
				connection_id: "personal-calendar",
				organization_id: null,
				organization_name: null,
			},
			{
				...service,
				connection_id: "development-calendar",
				organization_name: "Development",
				inherited_connection_ids: ["legacy-development-calendar"],
			},
		]);
		const { user } = renderWithProviders(<MyConnections />, {
			initialEntries: [
				"/user-settings/connections#connection-mcp_server-legacy-development-calendar",
			],
		});

		expect(
			screen.getByRole("combobox", { name: "Account for Calendar" }),
		).toHaveTextContent("Development");
		expect(
			screen
				.getAllByRole("group", { name: "Calendar" })
				.find((row) => row.getAttribute("aria-current") === "true"),
		).toHaveAttribute(
			"id",
			"connection-mcp_server-legacy-development-calendar",
		);
		await user.click(
			screen.getByRole("combobox", { name: "Account for Calendar" }),
		);
		await user.click(screen.getByRole("option", { name: "Personal" }));
		expect(
			screen.getByRole("combobox", { name: "Account for Calendar" }),
		).toHaveTextContent("Personal");
	});

	it("uses the canonical MCP connection ID when a prompt receives an inherited ID", async () => {
		const win = fakePopup();
		setup({
			...service,
			connection_id: "canonical-calendar",
			inherited_connection_ids: ["legacy-calendar"],
		});
		const { user } = renderWithProviders(
			<ConnectionPrompt
				connectionId="legacy-calendar"
				kind="mcp_server"
			/>,
		);
		await user.click(screen.getByRole("button", { name: "Connect" }));
		expect(mocks.post).toHaveBeenCalledWith(
			"/api/me/mcp-connections/{connection_id}/connect",
			{
				params: { path: { connection_id: "canonical-calendar" } },
				body: {},
			},
		);
		expect(win.location.replace).toHaveBeenCalledWith(
			"https://id.example.test/login",
		);
	});

	it("keeps connection status before the organization or instance name", () => {
		setup({ ...service, status: "connected" }, false, {
			...integration,
			instance_key: "Support",
			status: "connected",
		});
		renderWithProviders(<MyConnections />);
		const rows = screen.getAllByRole("group", { name: "Calendar" });
		expect(rows).toHaveLength(2);
		for (const row of rows) {
			expect(row).toHaveTextContent(/Connected(Support|Development)/);
		}
	});

	it("does not assign an organization name to a direct personal MCP connection", () => {
		setup({
			...service,
			organization_id: null,
			organization_name: null,
			status: "not_connected",
		});
		renderWithProviders(<MyConnections />);

		const row = screen
			.getAllByRole("group", { name: "Calendar" })
			.find((item) => item.textContent?.includes("MCP"));
		if (!row) throw new Error("Expected the MCP connection row");
		expect(row).toHaveTextContent("Not Connected");
		expect(row).not.toHaveTextContent("Development");
	});

	it.each([
		["integration", "int", "Integration"],
		["mcp_server", "mcp", "MCP"],
	] as const)(
		"focuses the matching %s in Settings with management actions",
		async (kind, id, label) => {
			setup({ ...service, status: "connected" }, false, {
				...integration,
				status: "connected",
			});
			renderWithProviders(
				<Routes>
					<Route
						path="/incoming/:connectionId"
						element={<ConnectionLink kind={kind} />}
					/>
					<Route
						path="/user-settings/connections"
						element={<MyConnections />}
					/>
				</Routes>,
				{ initialEntries: ["/incoming/" + id] },
			);
			const target = (
				await screen.findAllByRole("group", { name: "Calendar" })
			).find((row) => row.getAttribute("aria-current") === "true");
			expect(target).toHaveFocus();
			expect(within(target!).getByText(label)).toBeVisible();
			expect(
				within(target!).getByRole("button", { name: "Disconnect" }),
			).toBeEnabled();
			expect(
				screen.queryByRole("heading", { name: "My Connections" }),
			).toBeNull();
		},
	);
	it("reports a link to an unavailable account without selecting another connection", () => {
		renderWithProviders(<MyConnections />, {
			initialEntries: [
				"/user-settings/connections#connection-integration-unknown",
			],
		});
		expect(screen.getByRole("alert")).toHaveTextContent("isn’t available");
		expect(
			screen
				.getAllByRole("group")
				.every((row) => !row.hasAttribute("aria-current")),
		).toBe(true);
	});
	it("finishes sign-in in the original Chat without offering account management", async () => {
		const win = fakePopup();
		const done = vi.fn();
		function Conversation() {
			const location = useLocation();
			return (
				<>
					<output aria-label="Conversation">
						{location.pathname + location.search}
					</output>
					<NeedsReauthCard
						metadata={{ kind: "mcp_server", connection_id: "mcp" }}
						onConnected={done}
					/>
				</>
			);
		}
		const { user, rerender } = renderWithProviders(<Conversation />, {
			initialEntries: ["/chat/conversation?thread=one"],
		});
		await user.click(screen.getByRole("button", { name: "Connect" }));
		refreshMcp.mockResolvedValueOnce({
			data: [{ ...service, status: "connected" }],
		});
		act(() => {
			window.dispatchEvent(
				new MessageEvent("message", {
					origin: window.location.origin,
					source: win as unknown as Window,
					data: { type: "mcp_oauth_success", connection_id: "mcp" },
				}),
			);
		});
		await waitFor(() => expect(done).toHaveBeenCalledOnce());
		setup({ ...service, status: "connected" });
		rerender(<Conversation />);
		expect(screen.getByLabelText("Conversation")).toHaveTextContent(
			"/chat/conversation?thread=one",
		);
		expect(screen.getByText(/Connected/)).toBeVisible();
		expect(screen.queryByRole("button", { name: "Disconnect" })).toBeNull();
	});
	it("loads both kinds and retries stale queries without hiding available data", async () => {
		setup(service, true);
		const { user } = renderWithProviders(<MyConnections />);
		expect(screen.getAllByRole("group", { name: "Calendar" })).toHaveLength(
			2,
		);
		expect(screen.getByRole("alert")).toHaveTextContent("Some connections");
		await user.click(screen.getByRole("button", { name: "Retry Loading" }));
		expect(refreshMcp).toHaveBeenCalledOnce();
		expect(refreshIntegration).toHaveBeenCalledOnce();
		const refresh = screen.getByRole("button", { name: "Refresh" });
		expect(refresh).toHaveTextContent(/^$/);
		await user.hover(refresh);
		expect(await screen.findByRole("tooltip")).toHaveTextContent(
			"Refresh connections",
		);
		await user.click(refresh);
		expect(refreshMcp).toHaveBeenCalledTimes(2);
	});
	it("sends only personal fields, waits for the correct popup and rechecks after sign-in", async () => {
		const win = fakePopup();
		const done = vi.fn();
		const { user } = renderWithProviders(
			<ConnectionPrompt
				connectionId="int"
				kind="integration"
				onConnected={done}
			/>,
		);
		expect(screen.queryByLabelText("Workspace")).toBeNull();
		await user.click(screen.getByRole("button", { name: "Connect" }));
		expect(mocks.post).not.toHaveBeenCalled();
		await user.type(screen.getByLabelText("Workspace"), "lab");
		await user.click(
			screen.getByRole("button", { name: "Continue to Sign In" }),
		);
		expect(
			screen.getByRole("button", { name: "Signing In…" }),
		).toBeDisabled();
		expect(mocks.post).toHaveBeenCalledWith(
			"/api/integrations/{integration_id}/personal/oauth/authorize",
			expect.objectContaining({
				body: {
					fields: { workspace: "lab" },
					redirect_uri:
						window.location.origin + "/oauth/personal/int",
				},
			}),
		);
		expect(win.location.replace).toHaveBeenCalledWith(
			"https://id.example.test/login",
		);
		function notify(origin: string, source: unknown, id: string) {
			act(() => {
				window.dispatchEvent(
					new MessageEvent("message", {
						origin,
						source: source as Window,
						data: {
							type: "personal_oauth_success",
							connection_id: id,
						},
					}),
				);
			});
		}
		notify("https://other.example.test", win, "int");
		notify(window.location.origin, window, "int");
		notify(window.location.origin, win, "other");
		expect(done).not.toHaveBeenCalled();
		let confirm!: () => void;
		refreshIntegration.mockReturnValueOnce(
			new Promise((resolve) => {
				confirm = () =>
					resolve({
						data: [{ ...integration, status: "connected" }],
					});
			}),
		);
		notify(window.location.origin, win, "int");
		expect(screen.getByRole("status")).toHaveTextContent(
			"Confirming connection",
		);
		expect(screen.queryByText("Not Connected")).not.toBeInTheDocument();
		expect(
			screen.queryByRole("button", { name: "Connect" }),
		).not.toBeInTheDocument();
		expect(done).not.toHaveBeenCalled();
		confirm();
		await waitFor(() => expect(done).toHaveBeenCalledOnce());
		expect(win.close).toHaveBeenCalled();
		expect(refreshIntegration).toHaveBeenCalledOnce();
	});
	it("keeps the prompt open when the popup succeeds but the account is not connected", async () => {
		const win = fakePopup();
		const done = vi.fn();
		const { user } = renderWithProviders(
			<ConnectionPrompt
				connectionId="mcp"
				kind="mcp_server"
				onConnected={done}
			/>,
		);
		await user.click(screen.getByRole("button", { name: "Connect" }));
		act(() => {
			window.dispatchEvent(
				new MessageEvent("message", {
					origin: window.location.origin,
					source: win as unknown as Window,
					data: { type: "mcp_oauth_success", connection_id: "mcp" },
				}),
			);
		});
		expect(await screen.findByRole("alert")).toHaveTextContent(
			"account is not connected",
		);
		expect(done).not.toHaveBeenCalled();
		expect(screen.getByRole("button", { name: "Connect" })).toBeEnabled();
	});

	it("checks a closed popup once and allows retry if status cannot be loaded", async () => {
		vi.useFakeTimers();
		try {
			const win = fakePopup();
			const done = vi.fn();
			refreshMcp.mockRejectedValueOnce(new Error("offline"));
			renderWithProviders(
				<ConnectionPrompt
					connectionId="mcp"
					kind="mcp_server"
					onConnected={done}
				/>,
			);
			fireEvent.click(screen.getByRole("button", { name: "Connect" }));
			win.closed = true;
			await act(async () => {
				await vi.advanceTimersByTimeAsync(1000);
			});
			expect(refreshMcp).toHaveBeenCalledOnce();
			expect(done).not.toHaveBeenCalled();
			expect(screen.getByRole("alert")).toHaveTextContent(
				"Could not confirm the connection",
			);
			expect(
				screen.getByRole("button", { name: "Connect" }),
			).toBeEnabled();
		} finally {
			vi.useRealTimers();
		}
	});

	it.each([
		["access_denied", "AADSTS65004", "provider denied access"],
		[
			"invalid_client",
			"AADSTS650052",
			"service is enabled for your organization",
		],
		["invalid_request", "AADSTS165000", "finish in the same window"],
		["invalid_request", "AADSTS82007", "Microsoft rejected static consent"],
	])(
		"reports a safe sign-in failure for %s (%s)",
		async (reason, code, message) => {
			const win = fakePopup();
			const { user } = renderWithProviders(
				<ConnectionPrompt connectionId="mcp" kind="mcp_server" />,
			);
			await user.click(screen.getByRole("button", { name: "Connect" }));
			expect(mocks.post).toHaveBeenCalledWith(
				"/api/me/mcp-connections/{connection_id}/connect",
				{ params: { path: { connection_id: "mcp" } }, body: {} },
			);
			act(() => {
				window.dispatchEvent(
					new MessageEvent("message", {
						origin: window.location.origin,
						source: win as unknown as Window,
						data: {
							type: "mcp_oauth_error",
							connection_id: "mcp",
							reason,
							supportCode: code,
							error: "untrusted provider description",
						},
					}),
				);
			});
			expect(screen.getByRole("alert")).toHaveTextContent(code);
			expect(screen.getByRole("alert")).toHaveTextContent(message);
			expect(screen.getByRole("alert")).not.toHaveTextContent(
				"untrusted",
			);
			expect(
				screen.getByRole("button", { name: "Connect" }),
			).toBeEnabled();
			expect(win.close).toHaveBeenCalled();
		},
	);
	it("does not start OAuth after a blocked popup", () => {
		vi.spyOn(window, "open").mockReturnValue(null);
		renderWithProviders(
			<ConnectionPrompt connectionId="mcp" kind="mcp_server" />,
		);
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));
		expect(screen.getByRole("alert")).toHaveTextContent("Allow popups");
		expect(mocks.post).not.toHaveBeenCalled();
	});
	it("explains provider consent only after disconnect succeeds", async () => {
		setup({ ...service, status: "connected" });
		mocks.remove
			.mockResolvedValueOnce({ response: { ok: false } })
			.mockResolvedValueOnce({ response: { ok: true } });
		const { user } = renderWithProviders(<MyConnections />);
		await user.click(screen.getByRole("button", { name: "Disconnect" }));
		expect(await screen.findByRole("alert")).toHaveTextContent(
			"Could not disconnect",
		);
		await user.click(screen.getByRole("button", { name: "Disconnect" }));
		expect(refreshMcp).toHaveBeenCalledOnce();
		expect(mocks.disconnected).toHaveBeenCalledOnce();
		expect(mocks.disconnected).toHaveBeenCalledWith(
			"Disconnected from Bifrost",
			{
				description: expect.stringContaining("withdraw consent"),
			},
		);
		expect(screen.queryByRole("alert")).toBeNull();
	});
	it("keeps the list free of inputs and discards cancelled values", async () => {
		const { user } = renderWithProviders(<MyConnections />);
		const connect = within(
			screen.getAllByRole("group", { name: "Calendar" })[0]!,
		).getByRole("button", { name: "Connect" });
		expect(screen.queryByRole("textbox")).toBeNull();
		await user.click(connect);
		await user.type(screen.getByLabelText("Workspace"), "north");
		await user.click(screen.getByRole("button", { name: "Cancel" }));
		await user.click(connect);
		expect(screen.getByLabelText("Workspace")).toHaveValue("");
		expect(mocks.post).not.toHaveBeenCalled();
	});

	it("opens one setup step in the app and keeps managed fields out of the form", async () => {
		setup({
			...service,
			fields: [
				...service.fields,
				{
					key: "workspace",
					label: "Workspace",
					source: "missing",
					managed: false,
					has_value: false,
				},
			],
		});
		const { user } = renderWithProviders(
			<ConnectionGate
				refreshRequirements={vi.fn()}
				organizationId="org"
				requirements={[
					{
						name: "Calendar",
						kind: "mcp_server",
						needs_admin_setup: false,
					},
				]}
			>
				<p>App loaded</p>
			</ConnectionGate>,
		);
		await user.click(screen.getByRole("button", { name: "Connect" }));
		expect(screen.getByRole("dialog")).toHaveAccessibleName(
			"Connect Calendar",
		);
		expect(screen.getByLabelText("Workspace")).toBeVisible();
		expect(screen.queryByLabelText("Tenant ID")).toBeNull();
		await user.click(screen.getByRole("button", { name: "Back" }));
		expect(screen.getByRole("dialog")).toHaveAccessibleName(
			"Connect Your Accounts",
		);
		expect(screen.queryByText("App loaded")).toBeNull();
		expect(mocks.post).not.toHaveBeenCalled();
	});

	it("rechecks admin setup as well as the user grant when an App is blocked", async () => {
		setup();
		const refreshRequirements = vi.fn();
		const { user } = renderWithProviders(
			<ConnectionGate
				organizationId="org"
				refreshRequirements={refreshRequirements}
				requirements={[
					{
						name: "Calendar",
						kind: "mcp_server",
						needs_admin_setup: true,
					},
				]}
			>
				<p>App loaded</p>
			</ConnectionGate>,
		);
		await user.click(screen.getByRole("button", { name: "Check Again" }));
		expect(refreshRequirements).toHaveBeenCalledOnce();
		expect(refreshMcp).toHaveBeenCalledOnce();
		expect(screen.queryByText("App loaded")).toBeNull();
	});

	it("checks requirements by kind before mounting and never prompts for managed fields", () => {
		setup(service, false, { ...integration, status: "connected" });
		const app = (
			<ConnectionGate
				refreshRequirements={vi.fn()}
				organizationId="org"
				requirements={[
					{
						name: "Calendar",
						kind: "mcp_server",
						needs_admin_setup: false,
					},
				]}
			>
				<p>App loaded</p>
			</ConnectionGate>
		);
		const { rerender } = renderWithProviders(app);
		expect(screen.queryByText("App loaded")).toBeNull();
		expect(screen.getByRole("dialog")).toHaveTextContent(
			"Connect Your Accounts",
		);
		expect(screen.queryByLabelText("Tenant ID")).toBeNull();
		setup({ ...service, status: "connected" });
		rerender(
			<ConnectionGate
				refreshRequirements={vi.fn()}
				organizationId="org"
				requirements={[
					{
						name: "Calendar",
						kind: "mcp_server",
						needs_admin_setup: false,
					},
				]}
			>
				<p>App loaded</p>
			</ConnectionGate>,
		);
		expect(screen.getByText("App loaded")).toBeVisible();
	});

	it("does not satisfy a global app with an organization-specific MCP connection", () => {
		setup({ ...service, status: "connected" });
		renderWithProviders(
			<ConnectionGate
				refreshRequirements={vi.fn()}
				organizationId={null}
				requirements={[
					{
						name: "Calendar",
						kind: "mcp_server",
						needs_admin_setup: false,
					},
				]}
			>
				<p>App loaded</p>
			</ConnectionGate>,
		);
		expect(screen.queryByText("App loaded")).toBeNull();
		expect(screen.getByRole("dialog")).toHaveTextContent(
			"Connect Your Accounts",
		);
	});
});

describe("personal integration callback", () => {
	function callback(query: string) {
		const path = "/oauth/personal/int";
		window.history.replaceState(null, "", path + "?" + query);
		renderWithProviders(
			<Routes>
				<Route
					path="/oauth/personal/:integrationId"
					element={<PersonalCallback />}
				/>
			</Routes>,
			{ initialEntries: [path] },
		);
	}

	afterEach(() => {
		window.history.replaceState(null, "", "/");
		vi.unstubAllGlobals();
	});

	it("shows branded progress until the exchange completes, then confirms the account", async () => {
		let complete!: () => void;
		mocks.post.mockReturnValueOnce(
			new Promise((resolve) => {
				complete = () =>
					resolve({
						response: { ok: true },
						data: { success: true },
					});
			}),
		);
		callback("state=example&code=example");
		expect(
			screen.getByRole("heading", { name: "Bifrost" }),
		).toBeInTheDocument();
		expect(screen.getByRole("status")).toHaveAttribute("aria-busy", "true");
		expect(screen.getByRole("status")).toHaveTextContent(
			"Finishing sign-in",
		);
		complete();
		await waitFor(() =>
			expect(screen.getByRole("status")).toHaveTextContent(
				"Account connected",
			),
		);
		expect(screen.getByRole("status")).toHaveAttribute(
			"aria-busy",
			"false",
		);
	});

	it("reports a safe provider reason to the opener and clears the callback URL", () => {
		const postMessage = vi.fn();
		vi.stubGlobal("opener", { postMessage });
		vi.spyOn(window, "close").mockImplementation(() => {});
		callback(
			"error=access_denied&error_description=AADSTS65004%3A%20private&state=private",
		);
		expect(window.location.search).toBe("");
		expect(mocks.post).not.toHaveBeenCalled();
		expect(postMessage).toHaveBeenCalledWith(
			{
				type: "personal_oauth_error",
				connection_id: "int",
				reason: "access_denied",
				supportCode: "AADSTS65004",
			},
			window.location.origin,
		);
		expect(screen.getByRole("status")).toHaveTextContent(
			"The provider denied access",
		);
		expect(screen.getByRole("status")).not.toHaveTextContent("private");
	});

	it("does not report success when an HTTP 200 contains a failed exchange", async () => {
		mocks.post.mockResolvedValueOnce({
			response: { ok: true },
			data: { success: false, error_message: "AADSTS70000: private" },
		});
		callback("state=example&code=example");
		await waitFor(() =>
			expect(screen.getByRole("status")).toHaveTextContent(
				"could not exchange",
			),
		);
		expect(screen.getByRole("status")).toHaveTextContent("AADSTS70000");
		expect(screen.getByRole("status")).not.toHaveTextContent("private");
	});

	it("discards unrecognized error text and does not attempt a code exchange", () => {
		callback(
			"error=private&error_description=private&code=ignored&state=ignored",
		);
		expect(screen.getByRole("status")).toHaveTextContent(
			"could not authorize",
		);
		expect(screen.getByRole("status")).not.toHaveTextContent("private");
		expect(mocks.post).not.toHaveBeenCalled();
	});
});

it("lets a user review the requested scopes before connecting", async () => {
	setup();
	const { user } = renderWithProviders(<MyConnections />);
	await user.click(screen.getByText("Permissions (1)"));
	expect(screen.getByText("calendar.read")).toBeVisible();
	expect(mocks.post).not.toHaveBeenCalled();
});
