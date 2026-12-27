import { describe, expect, it, vi } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import type { AuthorizationTarget } from "@/lib/authorization";

const manageable = new Set<string>();
vi.mock("@/services/authorization", () => ({
	useAuthorization: () => ({
		canAt: (permission: string, target: AuthorizationTarget) =>
			permission === "events.readwrite" &&
			manageable.has(target.kind === "org" ? target.id : target.kind),
		canAnywhere: (permission: string) =>
			permission === "organizations.read",
	}),
}));

vi.mock("@/components/forms/OrganizationSelect", () => ({
	OrganizationSelect: ({
		id,
		onChange,
		showGlobal,
		loadOrganizations,
		filterOrganizations,
	}: {
		id: string;
		onChange: (value: string | null | undefined) => void;
		showGlobal: boolean;
		loadOrganizations: boolean;
		filterOrganizations: (organization: { id: string }) => boolean;
	}) => (
		<div id={id} data-load={loadOrganizations}>
			{showGlobal && (
				<button type="button" onClick={() => onChange(undefined)}>
					Global
				</button>
			)}
			{["org-1", "org-2"]
				.filter((orgId) => filterOrganizations({ id: orgId }))
				.map((orgId) => (
					<button
						key={orgId}
						type="button"
						onClick={() => onChange(orgId)}
					>
						{orgId}
					</button>
				))}
		</div>
	),
}));

import { EventSourceOrganizationField } from "./EventSourceOrganizationField";

function renderField(scopes: string[]) {
	manageable.clear();
	for (const scope of scopes) manageable.add(scope);
	const onChange = vi.fn();
	const view = renderWithProviders(
		<EventSourceOrganizationField
			value={null}
			onChange={onChange}
			disabled={false}
		/>,
	);
	return { ...view, onChange };
}

describe("EventSourceOrganizationField", () => {
	it("offers only the organizations where the user can manage sources", async () => {
		const { user, onChange } = renderField(["org-2"]);
		expect(
			screen.getAllByRole("button").map((button) => button.textContent),
		).toEqual(["org-2"]);
		await user.click(screen.getByRole("button", { name: "org-2" }));
		expect(onChange).toHaveBeenCalledWith("org-2");
	});

	it("reports the Global choice as null", async () => {
		const { user, onChange } = renderField(["global"]);
		await user.click(screen.getByRole("button", { name: "Global" }));
		expect(onChange).toHaveBeenCalledWith(null);
	});
});
