import { expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { TokenEndpointAuth } from "./TokenEndpointAuth";

it("keeps a saved confidential client confidential when changing the secret transport", async () => {
	const onChange = vi.fn();
	const { user } = renderWithProviders(
		<TokenEndpointAuth method="client_secret_post" onChange={onChange} allowPublic={false} />,
	);
	await user.click(screen.getByRole("combobox", { name: "Token Endpoint Authentication" }));
	expect(screen.queryByRole("option", { name: /Public Client/ })).not.toBeInTheDocument();
	await user.click(screen.getByRole("option", { name: "HTTP Basic" }));
	expect(onChange).toHaveBeenCalledWith("client_secret_basic");
});
