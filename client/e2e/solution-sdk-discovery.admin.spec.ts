import { test as base, expect, type AuthedApi } from "./fixtures/api-fixture";
import { buildSolutionZip } from "./fixtures/solution-zip";

function sdkSolutionZip(slug: string): Buffer {
	return buildSolutionZip([
		{
			path: "bifrost.solution.yaml",
			content: JSON.stringify({
				slug,
				name: "Bifrost Docs",
				module_name: "bifrost_docs",
				exports: { records: "modules/api/records.py" },
			}),
		},
		{
			path: "modules/api/records.py",
			content: `from bifrost import export\n\n@export\nasync def upsert(records: list) -> dict:\n    return {"processed": len(records)}\n`,
		},
	]);
}

async function waitForDeploy(api: AuthedApi, jobId: string) {
	await expect
		.poll(
			async () => {
				const response = await api.get(
					`/api/solutions/deploy-jobs/${jobId}`,
				);
				expect(
					response.ok(),
					`read deploy job: ${await response.text()}`,
				).toBe(true);
				const job = (await response.json()) as {
					status: string;
					error?: string;
				};
				if (job.status === "failed")
					throw new Error(job.error || "SDK deploy failed");
				return job.status;
			},
			{ timeout: 30000 },
		)
		.toBe("succeeded");
}

type SdkSolution = { id: string; slug: string };
const test = base.extend<{ sdkSolution: SdkSolution }>({
	sdkSolution: [
		async ({ api }, provide) => {
			const slug = `e2e-sdk-discovery-${crypto.randomUUID()}`;
			const create = await api.post("/api/solutions", {
				data: {
					slug,
					name: "Bifrost Docs",
					organization_id: null,
					allow_sdk_access: true,
				},
			});
			expect(
				create.ok(),
				`create SDK Solution: ${await create.text()}`,
			).toBe(true);
			const { id } = (await create.json()) as { id: string };
			try {
				const deploy = await api.post(
					`/api/solutions/${id}/deploy?force=true`,
					{
						multipart: {
							file: {
								name: `${slug}.zip`,
								mimeType: "application/zip",
								buffer: sdkSolutionZip(slug),
							},
						},
					},
				);
				expect(
					deploy.status(),
					`deploy SDK Solution: ${await deploy.text()}`,
				).toBe(202);
				const { deploy_job_id: jobId } = (await deploy.json()) as {
					deploy_job_id: string;
				};
				await waitForDeploy(api, jobId);
				await provide({ id, slug });
			} finally {
				await api.delete(`/api/solutions/${id}`, {
					params: { confirm: slug },
				});
			}
		},
		{ timeout: 30000 },
	],
});

test("admin discovers a deployed Solution SDK and its workflow syntax", async ({
	page,
	sdkSolution,
}) => {
	await page.goto(`/solutions/${sdkSolution.id}?tab=sdk`);
	await expect(
		page.getByRole("heading", { name: "Solution SDK" }),
	).toBeVisible({ timeout: 15000 });
	await expect(page.getByText("records.upsert", { exact: true })).toBeVisible();
	await expect(page.getByLabel("Direct SDK usage")).toContainText(
		"from solutions.bifrost_docs import records",
	);
	await expect(page.getByLabel("Bound SDK usage")).toContainText(
		`docs = await solutions.bind('${sdkSolution.slug}', installation_id='${sdkSolution.id}')`,
	);
});
