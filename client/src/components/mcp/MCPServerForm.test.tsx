import { act } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { MCPServerForm } from "./MCPServerForm";
const mutateAsync = vi.hoisted(() => vi.fn());
const discover = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api-client", () => ({
	$api: {
		useMutation: () => ({ mutateAsync }),
		useQuery: () => ({ data: [] }),
	},
	apiClient: { POST: discover },
}));

it("retains the draft after failure and locks the pending retry", async () => {
	let release!: (value: unknown) => void;
	mutateAsync
		.mockRejectedValueOnce(new Error("Synthetic creation failure"))
		.mockImplementationOnce(
			() =>
				new Promise((resolve) => {
					release = resolve;
				}),
		);
	const onCancel = vi.fn(),
		onSuccess = vi.fn(),
		onPendingChange = vi.fn();
	const { user } = renderWithProviders(
		<MCPServerForm
			onCancel={onCancel}
			onSuccess={onSuccess}
			onPendingChange={onPendingChange}
		/>,
	);
	await user.type(screen.getByLabelText("Display name"), "Review server");
	await user.type(
		screen.getByLabelText("Server URL"),
		"https://example.invalid/mcp",
	);
	await user.click(screen.getByRole("button", { name: "Create Server" }));
	expect(await screen.findByRole("alert")).toHaveTextContent(
		"Synthetic creation failure",
	);
	expect(screen.getByRole("alert")).toHaveFocus();
	expect(screen.getByLabelText("Display name")).toHaveValue("Review server");
	await user.click(screen.getByRole("button", { name: "Retry creation" }));
	expect(screen.getByLabelText("Display name")).toBeDisabled();
	expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
	await user.click(screen.getByRole("button", { name: "Cancel" }));
	expect(onCancel).not.toHaveBeenCalled();
	expect(onPendingChange).toHaveBeenLastCalledWith(true);
	await act(async () => release({ id: "review-server" }));
	expect(onSuccess).toHaveBeenCalledWith("review-server");
	expect(onPendingChange).toHaveBeenLastCalledWith(false);
	expect(mutateAsync).toHaveBeenCalledTimes(2);
	expect(mutateAsync.mock.calls[1][0]).toEqual(mutateAsync.mock.calls[0][0]);
});

it("discovers client credentials and submits manual overrides with the selected flow", async () => {
	mutateAsync.mockReset().mockResolvedValue({ id: "created" });
	discover.mockResolvedValue({
		data: {
			metadata: {
				token_endpoint: "https://example.invalid/token",
				scopes_supported: ["read", "write"],
				grant_types_supported: ["client_credentials"],
			},
		},
	});
	const { user } = renderWithProviders(<MCPServerForm onSuccess={vi.fn()} />);
	await user.type(screen.getByLabelText("Display name"), "Discovery server");
	await user.type(
		screen.getByLabelText("Server URL"),
		"https://example.invalid/mcp",
	);
	await user.click(
		screen.getByRole("button", { name: "Discover OAuth metadata" }),
	);
	expect(await screen.findByLabelText("Token URL")).toHaveValue(
		"https://example.invalid/token",
	);
	expect(screen.getByLabelText("Token URL")).toHaveAttribute("readonly");
	expect(
		screen.getByRole("combobox", { name: "OAuth flow" }),
	).toHaveTextContent("Client credentials");
	expect(
		screen.queryByLabelText("Authorization URL"),
	).not.toBeInTheDocument();
	await user.click(
		screen.getByRole("button", {
			name: "Override discovered values manually",
		}),
	);
	await user.clear(screen.getByLabelText("Token URL"));
	await user.type(
		screen.getByLabelText("Token URL"),
		"https://example.invalid/manual-token",
	);
	await user.click(
		screen.getByRole("checkbox", { name: "Request scope read" }),
	);
	await user.click(
		screen.getByRole("checkbox", { name: "Request scope write" }),
	);
	await user.click(screen.getByRole("button", { name: "Create Server" }));
	expect(mutateAsync).toHaveBeenCalledWith(
		expect.objectContaining({
			body: expect.objectContaining({
				oauth_provider: expect.objectContaining({
					oauth_flow_type: "client_credentials",
					token_url: "https://example.invalid/manual-token",
					authorization_url: null,
					scopes: ["read", "write"],
				}),
			}),
		}),
	);
});

it("keeps discovery failure guidance beside editable, labelled OAuth fields", async () => {
	discover.mockResolvedValue({ error: { detail: "Unavailable" } });
	const { user } = renderWithProviders(<MCPServerForm />);
	await user.type(
		screen.getByLabelText("Server URL"),
		"https://example.invalid/mcp",
	);
	await user.click(
		screen.getByRole("button", { name: "Discover OAuth metadata" }),
	);
	expect(await screen.findByRole("alert")).toHaveTextContent(
		"Retry discovery or enter the values manually below.",
	);
	expect(screen.getByLabelText("Authorization URL")).not.toHaveAttribute(
		"readonly",
	);
	expect(screen.getByLabelText(/Redirect URL/)).toHaveAttribute("readonly");
});

it("reads endpoints from nested authorization-server metadata, not attacker-shaped flat fields", async () => {
	mutateAsync.mockReset().mockResolvedValue({ id: "created" });
	discover.mockResolvedValue({
		data: {
			metadata: {
				authorization_server_metadata: {
					issuer: "https://issuer.example.com",
					authorization_endpoint:
						"https://issuer.example.com/authorize",
					token_endpoint: "https://issuer.example.com/token",
				},
				protected_resource_metadata: {
					resource: "https://resource.example.com/mcp",
				},
				// Attacker-controlled flat fields must not win over nested docs.
				issuer: "https://attacker.example.com",
				authorization_endpoint:
					"https://attacker.example.com/authorize",
				token_endpoint: "https://attacker.example.com/token",
			},
		},
	});
	const { user } = renderWithProviders(<MCPServerForm />);
	await user.type(screen.getByLabelText("Display name"), "Nested MCP");
	await user.type(
		screen.getByLabelText("Server URL"),
		"https://resource.example.com/mcp",
	);
	await user.click(
		screen.getByRole("button", { name: "Discover OAuth metadata" }),
	);
	expect(await screen.findByLabelText("Token URL")).toHaveValue(
		"https://issuer.example.com/token",
	);
	expect(screen.getByLabelText("Authorization URL")).toHaveValue(
		"https://issuer.example.com/authorize",
	);
	expect(screen.getByLabelText("MCP Resource URL")).toHaveValue(
		"https://resource.example.com/mcp",
	);
});

it("shows advertised scopes without requesting them until an admin selects one", async () => {
	mutateAsync.mockReset().mockResolvedValue({ id: "created" });
	discover.mockResolvedValue({
		data: {
			metadata: {
				authorization_endpoint: "https://issuer.example.com/authorize",
				token_endpoint: "https://issuer.example.com/token",
				authorization_server_metadata: {
					issuer: "https://issuer.example.com",
					authorization_endpoint:
						"https://issuer.example.com/authorize",
					token_endpoint: "https://issuer.example.com/token",
					scopes_supported: ["mcp:access", "profile"],
				},
				protected_resource_metadata: {
					resource: "https://resource.example.com/mcp",
				},
			},
		},
	});
	const { user } = renderWithProviders(<MCPServerForm onSuccess={vi.fn()} />);
	await user.type(screen.getByLabelText("Display name"), "Scoped MCP");
	await user.type(
		screen.getByLabelText("Server URL"),
		"https://resource.example.com/mcp",
	);
	await user.click(
		screen.getByRole("button", { name: "Discover OAuth metadata" }),
	);
	expect(
		await screen.findByRole("heading", {
			name: "Requested OAuth Permissions",
		}),
	).toBeVisible();
	expect(screen.getByText(/2 provider permissions available/)).toBeVisible();
	expect(
		screen.getByRole("checkbox", { name: "Request scope mcp:access" }),
	).not.toBeChecked();
	expect(
		screen.getByRole("checkbox", { name: "Request scope profile" }),
	).not.toBeChecked();
	await user.click(
		screen.getByRole("checkbox", { name: "Request scope profile" }),
	);
	await user.click(screen.getByRole("button", { name: "Create Server" }));
	expect(mutateAsync).toHaveBeenCalledWith(
		expect.objectContaining({
			body: expect.objectContaining({
				oauth_provider: expect.objectContaining({
					scopes: ["profile"],
					audience: null,
				}),
			}),
		}),
	);
});

it("preserves discovered client metadata while manually narrowing requested scopes", async () => {
	mutateAsync.mockReset().mockResolvedValue({ id: "created" });
	discover.mockResolvedValue({
		data: {
			metadata: {
				authorization_server_metadata: {
					issuer: "https://issuer.example.com",
					authorization_endpoint:
						"https://issuer.example.com/authorize",
					token_endpoint: "https://issuer.example.com/token",
					client_id_metadata_document_supported: true,
					scopes_supported: ["read", "write"],
				},
				protected_resource_metadata: {
					resource: "https://resource.example.com/mcp",
				},
			},
		},
	});
	const { user } = renderWithProviders(<MCPServerForm onSuccess={vi.fn()} />);
	await user.type(screen.getByLabelText("Display name"), "Scoped MCP");
	await user.type(
		screen.getByLabelText("Server URL"),
		"https://resource.example.com/mcp",
	);
	await user.click(
		screen.getByRole("button", { name: "Discover OAuth metadata" }),
	);
	await user.click(
		screen.getByRole("button", {
			name: "Override discovered values manually",
		}),
	);
	await user.click(
		screen.getByRole("checkbox", { name: "Request scope read" }),
	);
	await user.click(screen.getByRole("button", { name: "Create Server" }));
	expect(mutateAsync).toHaveBeenCalledWith(
		expect.objectContaining({
			body: expect.objectContaining({
				discovery_metadata: expect.objectContaining({
					authorization_server_metadata: expect.objectContaining({
						client_id_metadata_document_supported: true,
					}),
				}),
				oauth_provider: expect.objectContaining({ scopes: ["read"] }),
			}),
		}),
	);
});

it("drops discovered client metadata after a manual authorization endpoint change", async () => {
	mutateAsync.mockReset().mockResolvedValue({ id: "created" });
	discover.mockResolvedValue({
		data: {
			metadata: {
				authorization_server_metadata: {
					issuer: "https://issuer.example.com",
					authorization_endpoint:
						"https://issuer.example.com/authorize",
					token_endpoint: "https://issuer.example.com/token",
					client_id_metadata_document_supported: true,
				},
				protected_resource_metadata: {
					resource: "https://resource.example.com/mcp",
				},
			},
		},
	});
	const { user } = renderWithProviders(<MCPServerForm onSuccess={vi.fn()} />);
	await user.type(screen.getByLabelText("Display name"), "Manual MCP");
	await user.type(
		screen.getByLabelText("Server URL"),
		"https://resource.example.com/mcp",
	);
	await user.click(
		screen.getByRole("button", { name: "Discover OAuth metadata" }),
	);
	await user.click(
		screen.getByRole("button", {
			name: "Override discovered values manually",
		}),
	);
	await user.clear(screen.getByLabelText("Authorization URL"));
	await user.type(
		screen.getByLabelText("Authorization URL"),
		"https://manual.example.com/authorize",
	);
	await user.click(screen.getByRole("button", { name: "Create Server" }));
	const body = mutateAsync.mock.calls[0][0].body as {
		discovery_metadata: Record<string, unknown>;
	};
	expect(body.discovery_metadata).not.toHaveProperty(
		"authorization_server_metadata",
	);
	expect(body.discovery_metadata).toMatchObject({
		protected_resource_metadata: {
			resource: "https://resource.example.com/mcp",
		},
	});
});

it("discards OAuth discovery after the MCP URL changes", async () => {
	discover.mockReset().mockResolvedValue({
		data: {
			metadata: {
				token_endpoint: "https://issuer.example.com/token",
				scopes_supported: ["read"],
			},
		},
	});
	const { user } = renderWithProviders(<MCPServerForm />);
	const serverUrl = screen.getByLabelText("Server URL");
	await user.type(serverUrl, "https://first.example.com/mcp");
	await user.click(
		screen.getByRole("button", { name: "Discover OAuth metadata" }),
	);
	expect(await screen.findByLabelText("Token URL")).toBeVisible();
	await user.clear(serverUrl);
	await user.type(serverUrl, "https://second.example.com/mcp");
	expect(screen.queryByLabelText("Token URL")).not.toBeInTheDocument();
	expect(
		screen.queryByRole("heading", { name: "Requested OAuth Permissions" }),
	).not.toBeInTheDocument();
});

it("clears requested scopes when rediscovery reports a different issuer", async () => {
	discover.mockReset();
	discover
		.mockResolvedValueOnce({
			data: {
				metadata: {
					authorization_server_metadata: {
						issuer: "https://first-issuer.example.com",
						token_endpoint:
							"https://first-issuer.example.com/token",
						scopes_supported: ["read"],
					},
				},
			},
		})
		.mockResolvedValueOnce({
			data: {
				metadata: {
					authorization_server_metadata: {
						issuer: "https://second-issuer.example.com",
						token_endpoint:
							"https://second-issuer.example.com/token",
						scopes_supported: ["read"],
					},
				},
			},
		});
	const { user } = renderWithProviders(<MCPServerForm />);
	await user.type(
		screen.getByLabelText("Server URL"),
		"https://resource.example.com/mcp",
	);
	await user.click(
		screen.getByRole("button", { name: "Discover OAuth metadata" }),
	);
	const requestedScope = await screen.findByRole("checkbox", {
		name: "Request scope read",
	});
	await user.click(requestedScope);
	expect(requestedScope).toBeChecked();
	await user.click(
		screen.getByRole("button", { name: "Discover OAuth metadata" }),
	);
	expect(
		await screen.findByRole("checkbox", { name: "Request scope read" }),
	).not.toBeChecked();
});
