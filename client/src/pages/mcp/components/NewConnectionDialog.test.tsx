import { beforeEach, expect, it, vi } from "vitest";
import { renderWithProviders, screen, waitFor } from "@/test-utils";
import { NewConnectionDialog } from "./NewConnectionDialog";

const mocks = vi.hoisted(() => ({
	reload: vi.fn(),
	mutate: vi.fn(),
	authFetch: vi.fn(),
	orgError: true,
	organizations: [] as { id: string; name: string }[],
}));
vi.mock("@/hooks/useOrganizations", () => ({
	useOrganizations: () => ({
		data: mocks.organizations,
		isError: mocks.orgError,
		isLoading: false,
		isFetching: false,
		refetch: mocks.reload,
	}),
}));
vi.mock("@/lib/api-client", () => ({
	$api: {
		useMutation: () => ({ mutateAsync: mocks.mutate, isPending: false }),
	},
	authFetch: mocks.authFetch,
}));
beforeEach(() => {
	vi.clearAllMocks();
	mocks.orgError = true;
	mocks.organizations = [];
	mocks.mutate.mockResolvedValue({ id: "connection-1" });
	mocks.authFetch.mockResolvedValue(
		Response.json([
			{
				id: "entra-attendance",
				name: "Teams Attendance",
				client_id: "client-123",
				token_endpoint: "https://login.example.test/token",
				scope: "https://graph.microsoft.com/.default",
			},
		]),
	);
});

it("offers lookup recovery without allowing a connection with unavailable organizations", async () => {
	const { user } = renderWithProviders(
		<NewConnectionDialog open onOpenChange={vi.fn()} serverId="server" />,
	);
	expect(screen.getByRole("alert")).toHaveTextContent(
		"Could not load organizations.",
	);
	expect(
		screen.getByRole("combobox", { name: "Organization" }),
	).toBeDisabled();
	expect(screen.getByRole("button", { name: "Create" })).toBeDisabled();
	await user.type(screen.getByLabelText("Client ID"), "retained-client");
	await user.click(
		screen.getByRole("button", { name: "Retry organizations" }),
	);
	expect(mocks.reload).toHaveBeenCalledOnce();
	expect(screen.getByLabelText("Client ID")).toHaveValue("retained-client");
	expect(mocks.mutate).not.toHaveBeenCalled();
});

it("distinguishes a successful empty lookup from a failed lookup", () => {
	mocks.orgError = false;
	renderWithProviders(
		<NewConnectionDialog open onOpenChange={vi.fn()} serverId="server" />,
	);
	expect(
		screen.getByText("No organizations are available for this connection."),
	).toBeVisible();
	expect(screen.queryByRole("alert")).not.toBeInTheDocument();
	expect(screen.getByRole("button", { name: "Create" })).toBeDisabled();
});

it("uses a selected workload source instead of a browser-provided secret", async () => {
	mocks.orgError = false;
	mocks.organizations = [{ id: "org-1", name: "Acme" }];
	const { user } = renderWithProviders(
		<NewConnectionDialog
			open
			onOpenChange={vi.fn()}
			serverId="server-1"
			isClientCredentials
		/>,
	);

	await user.click(screen.getByRole("combobox", { name: "Organization" }));
	await user.click(screen.getByRole("option", { name: "Acme" }));
	await user.click(
		screen.getByRole("combobox", { name: "Client Authentication" }),
	);
	await user.click(screen.getByRole("option", { name: "Workload JWT" }));
	await waitFor(() => expect(mocks.authFetch).toHaveBeenCalledOnce());
	await user.click(
		screen.getByRole("combobox", { name: "Identity Source" }),
	);
	await user.click(screen.getByRole("option", { name: "Teams Attendance" }));
	await user.click(
		screen.getByRole("button", { name: "Verify and Save" }),
	);

	await waitFor(() => expect(mocks.mutate).toHaveBeenCalledOnce());
	expect(mocks.mutate).toHaveBeenCalledWith({
		body: expect.objectContaining({
			server_id: "server-1",
			organization_id: "org-1",
			client_id: "client-123",
			assertion_source_id: "entra-attendance",
		}),
	});
	expect(mocks.mutate.mock.calls[0][0].body).not.toHaveProperty(
		"client_secret",
	);
});


vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({ canAt: () => false }),
}));
