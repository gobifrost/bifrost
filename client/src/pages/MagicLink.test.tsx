import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { MagicLink } from "./MagicLink";

vi.mock("@/contexts/OrgScopeContext", () => ({
	useOrgScope: () => ({
		applicationName: null,
		brandingLoaded: true,
		logoLoaded: true,
	}),
}));

afterEach(() => vi.unstubAllGlobals());

it.each([
	{ displayName: null, expected: "Continue to Bifrost" },
	{
		displayName: "<b>Review Desk</b>",
		expected: "Continue to <b>Review Desk</b>",
	},
])(
	"requires explicit confirmation and renders label $expected as text",
	async ({ displayName, expected }) => {
		const fetch = vi
			.fn()
			.mockResolvedValueOnce(Response.json({ display_name: displayName }))
			.mockResolvedValueOnce(new Response(null, { status: 401 }));
		vi.stubGlobal("fetch", fetch);

		render(<MagicLink token="fake-test-credential" />);

		expect(
			screen.getByRole("heading", { name: "Bifrost" }),
		).toBeInTheDocument();
		const button = await screen.findByRole("button", { name: expected });
		expect(button.querySelector("b")).toBeNull();
		expect(fetch).toHaveBeenCalledTimes(1);
		expect(fetch.mock.calls[0][0]).toBe("/auth/magic-link/presentation");

		fireEvent.click(button);
		expect(await screen.findByRole("alert")).toHaveTextContent(
			"Ask the sender for a new link.",
		);
		expect(fetch.mock.calls[1][0]).toBe("/auth/magic-link/redeem");
	},
);

it("shows the standard unavailable state when there is no credential", () => {
	const fetch = vi.fn();
	vi.stubGlobal("fetch", fetch);
	render(<MagicLink />);
	expect(screen.getByRole("alert")).toHaveTextContent(
		"This sign-in link is unavailable.",
	);
	expect(fetch).not.toHaveBeenCalled();
});


it.each([
	{ displayName: null, buttonName: "Continue to Review Desk", logo: "V0VCUA==" },
	{ displayName: "Quarterly Review", buttonName: "Continue to Quarterly Review", logo: null },
])("uses the app identity with $buttonName", async ({ displayName, buttonName, logo }) => {
	const fetch = vi.fn().mockResolvedValue(
		Response.json({ app_name: "Review Desk", app_logo_webp: logo, display_name: displayName }),
	);
	vi.stubGlobal("fetch", fetch);

	render(<MagicLink token="fake-test-credential" />);

	expect(await screen.findByRole("heading", { name: "Review Desk" })).toBeVisible();
	expect(screen.getByRole("button", { name: buttonName })).toBeEnabled();
	expect(screen.getByText("Confirm to sign in with Bifrost.")).toBeVisible();
	if (logo) {
		expect(screen.getByRole("img", { name: "Review Desk" })).toHaveAttribute(
			"src",
			`data:image/webp;base64,${logo}`,
		);
	} else {
		expect(screen.getByRole("img", { name: "Bifrost" })).toBeVisible();
	}
	expect(fetch).toHaveBeenCalledTimes(1);
});
