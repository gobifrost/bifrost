/**
 * Workflow access panel — admin happy path.
 *
 * A Platform Admin opens a Contoso workflow's settings on the Access tab: it
 * runs unattended as Contoso's Default Identity. They choose a custom Contoso
 * identity instead, which saves right away, and Recommended Access waits for
 * the workflow's first runs.
 */

import { randomUUID } from "node:crypto";

import { test, expect, type AuthedApi } from "./fixtures/api-fixture";
import { buildSolutionZip } from "./fixtures/solution-zip";

const SUFFIX = randomUUID().replaceAll("-", "").slice(0, 12);
const ORG_NAME = `Contoso ${SUFFIX}`;
const IDENTITY_NAME = `Contoso Ticket Sync ${SUFFIX}`;
const WORKFLOW_NAME = `access_panel_${SUFFIX}`;
const WORKFLOW_PATH = `${WORKFLOW_NAME}.py`;

async function readWorkflow(api: AuthedApi, id: string) {
	const response = await api.get("/api/workflows");
	expect(response.ok()).toBe(true);
	const workflows = (await response.json()) as Array<{
		id: string;
		run_identity_id: string | null;
	}>;
	const workflow = workflows.find((item) => item.id === id);
	expect(workflow, "Seeded workflow appears in inventory").toBeDefined();
	return workflow!;
}

test.describe("Workflow access panel", () => {
	let organizationId: string;
	let identityId: string;
	let workflowId: string;

	test.beforeAll(async ({ api }) => {
		const org = await api.post("/api/organizations", {
			data: { name: ORG_NAME, domain: `contoso-${SUFFIX}.gobifrost.dev` },
		});
		expect(org.ok(), `create organization: ${await org.text()}`).toBe(true);
		organizationId = ((await org.json()) as { id: string }).id;

		const identity = await api.post("/api/identities", {
			data: { name: IDENTITY_NAME, organization_id: organizationId },
		});
		expect(identity.ok(), `create identity: ${await identity.text()}`).toBe(
			true,
		);
		identityId = ((await identity.json()) as { id: string }).id;

		const write = await api.put("/api/files/editor/content", {
			data: {
				path: WORKFLOW_PATH,
				encoding: "utf-8",
				content: `from bifrost import workflow\n\n@workflow(name="${WORKFLOW_NAME}")\nasync def ${WORKFLOW_NAME}() -> dict:\n    return {"ok": True}\n`,
			},
		});
		expect(write.ok(), `write workflow: ${write.status()}`).toBe(true);
		const register = await api.post("/api/workflows/register", {
			data: { path: WORKFLOW_PATH, function_name: WORKFLOW_NAME },
		});
		expect(
			register.ok(),
			`register workflow: ${await register.text()}`,
		).toBe(true);
		workflowId = ((await register.json()) as { id: string }).id;
		const scoped = await api.patch(`/api/workflows/${workflowId}`, {
			data: { organization_id: organizationId },
		});
		expect(
			scoped.ok(),
			`scope workflow to ${ORG_NAME}: ${await scoped.text()}`,
		).toBe(true);
	});

	test.afterAll(async ({ api }) => {
		// The identity can't be deleted while the workflow runs as it.
		if (workflowId) {
			const reset = await api.patch(`/api/workflows/${workflowId}`, {
				data: { run_identity_id: null },
			});
			expect([200, 404]).toContain(reset.status());
		}
		const removed = await api.delete(
			`/api/files/editor?path=${encodeURIComponent(WORKFLOW_PATH)}`,
		);
		expect([200, 204, 404]).toContain(removed.status());
		const removals = [
			identityId && `/api/identities/${identityId}`,
			organizationId && `/api/organizations/${organizationId}`,
		].filter((path): path is string => !!path);
		for (const path of removals) {
			const deleted = await api.delete(path);
			expect([200, 204, 404]).toContain(deleted.status());
		}
	});

	test("WORKFLOW-ACCESS-01 chooses who a workflow runs as unattended", async ({
		page,
		api,
	}) => {
		await page.goto("/workflows");
		await page
			.getByPlaceholder("Search by name, description, or category...")
			.fill(WORKFLOW_NAME);
		await page
			.getByRole("button", {
				name: `${WORKFLOW_NAME} actions`,
				exact: true,
			})
			.click();
		await page.getByRole("menuitem", { name: "Edit", exact: true }).click();
		const dialog = page.getByRole("dialog", {
			name: "Edit Workflow Settings",
		});
		await dialog.getByRole("tab", { name: "Access", exact: true }).click();
		await expect(
			dialog.getByText("Full Access", { exact: true }),
		).toBeVisible();
		await expect(
			dialog.getByText(
				"Full Access adds every permission, including Secrets, within the run user's organization reach.",
			),
		).toBeVisible();

		const runsAs = dialog.getByRole("combobox", {
			name: "Runs Unattended As",
		});
		await expect(runsAs).toContainText("Default Identity");
		await expect(runsAs).toContainText(`${ORG_NAME} · Default`);

		await runsAs.click();
		await page.getByPlaceholder("Search identities").fill(IDENTITY_NAME);
		await page.getByRole("option", { name: IDENTITY_NAME }).click();
		await expect(page.getByText("Identity changed")).toBeVisible();
		await expect(runsAs).toContainText(IDENTITY_NAME);
		await expect(runsAs).toContainText(`${ORG_NAME} · Custom`);
		expect((await readWorkflow(api, workflowId)).run_identity_id).toBe(
			identityId,
		);
		const unattended = dialog.getByRole("region", {
			name: "Runs Unattended As",
		});
		await expect(unattended).toContainText(
			`${IDENTITY_NAME} · ${ORG_NAME} can reach:`,
		);
		await expect(unattended).toContainText(
			"When a person starts this workflow, it runs as that person instead.",
		);
		await expect(
			unattended.getByRole("button", {
				name: "Create a dedicated identity for this workflow",
			}),
		).toBeVisible();

		await expect(
			dialog
				.getByRole("region", { name: "Recommended Access" })
				.getByText("No Runs Observed Yet"),
		).toBeVisible();
	});
});

test("chooses an unattended identity for an installed Solution workflow", async ({
	page,
	api,
}) => {
	const slug = `e2e-run-as-${randomUUID()}`;
	const workflowName = `solution_run_as_${slug.slice(-12)}`;
	const workflowPath = "workflows/run.py";
	const identityName = `Solution Runner ${slug.slice(-12)}`;
	const solution = await api.post("/api/solutions", {
		data: { slug, name: slug, organization_id: null },
	});
	expect(solution.ok(), await solution.text()).toBe(true);
	const { id: solutionId } = (await solution.json()) as { id: string };
	let identityId: string | undefined;

	try {
		const manifestId = randomUUID();
		const bundle = buildSolutionZip([
			{
				path: "bifrost.solution.yaml",
				content: JSON.stringify({
					slug,
					name: slug,
					global_repo_access: false,
				}),
			},
			{
				path: workflowPath,
				content:
					"from bifrost import workflow\n@workflow\nasync def run():\n    return {}\n",
			},
			{
				path: ".bifrost/workflows.yaml",
				content: JSON.stringify({
					workflows: {
						[manifestId]: {
							id: manifestId,
							name: workflowName,
							function_name: "run",
							path: workflowPath,
							type: "workflow",
						},
					},
				}),
			},
		]);
		const deploy = await api.post(`/api/solutions/${solutionId}/deploy`, {
			multipart: {
				file: {
					name: `${slug}.zip`,
					mimeType: "application/zip",
					buffer: bundle,
				},
			},
		});
		expect(deploy.status(), await deploy.text()).toBe(202);
		const { deploy_job_id: jobId } = (await deploy.json()) as {
			deploy_job_id: string;
		};
		await expect
			.poll(
				async () => {
					const job = await api.get(
						`/api/solutions/deploy-jobs/${jobId}`,
					);
					expect(job.ok(), await job.text()).toBe(true);
					const { status, error } = (await job.json()) as {
						status: string;
						error?: string;
					};
					if (status === "failed")
						throw new Error(error || "Solution deployment failed");
					return status;
				},
				{ timeout: 30_000 },
			)
			.toBe("succeeded");

		const identity = await api.post("/api/identities", {
			data: { name: identityName, organization_id: null },
		});
		expect(identity.status(), await identity.text()).toBe(201);
		identityId = ((await identity.json()) as { id: string }).id;

		await page.goto("/workflows");
		await page
			.getByPlaceholder("Search by name, description, or category...")
			.fill(workflowName);
		await page
			.getByRole("button", {
				name: `${workflowName} actions`,
				exact: true,
			})
			.click();
		await page
			.getByRole("menuitem", { name: "View Settings", exact: true })
			.click();
		const dialog = page.getByRole("dialog", {
			name: "Edit Workflow Settings",
		});
		await dialog.getByRole("tab", { name: "Access", exact: true }).click();
		const identityPicker = dialog.getByRole("combobox", {
			name: "Runs Unattended As",
		});
		await expect(identityPicker).toContainText("Default Identity");
		await identityPicker.click();
		await page.getByPlaceholder("Search identities").fill(identityName);
		await page.getByRole("option", { name: identityName }).click();
		await expect(page.getByText("Identity changed")).toBeVisible();
		await expect(identityPicker).toContainText(identityName);
	} finally {
		const deleted = await api.delete(`/api/solutions/${solutionId}`, {
			params: { confirm: slug },
		});
		expect(deleted.ok(), await deleted.text()).toBe(true);
		if (identityId) {
			const removed = await api.delete(`/api/identities/${identityId}`);
			expect(removed.ok(), await removed.text()).toBe(true);
		}
	}
});
