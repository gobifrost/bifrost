import { beforeEach, describe, expect, it, vi } from "vitest";

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockPatch = vi.fn();
const mockPut = vi.fn();
const mockDelete = vi.fn();
const mockAuthFetch = vi.fn();

vi.mock("@/lib/api-client", () => ({
	apiClient: {
		GET: (...args: unknown[]) => mockGet(...args),
		POST: (...args: unknown[]) => mockPost(...args),
		PATCH: (...args: unknown[]) => mockPatch(...args),
		PUT: (...args: unknown[]) => mockPut(...args),
		DELETE: (...args: unknown[]) => mockDelete(...args),
	},
	authFetch: (...args: unknown[]) => mockAuthFetch(...args),
}));

import {
	deleteSolution,
	getSolutionGitSources,
	createSolutionExportJob,
	downloadSolutionExportJob,
	disconnectSolutionGit,
	getSolution,
	getSolutionEntities,
	getSolutionExportJob,
	getSolutionReadme,
	getSolutionSdkStatus,
	installSolution,
	installSolutionFromRepo,
	listSolutionExportJobs,
	listSolutions,
	previewInstall,
	pollDeployJobToSolution,
	SolutionPermissionError,
	previewSolutionFromRepo,
	previewWorkspaceBundle,
	previewWorkspaceBundleFromRepo,
	importWorkspaceBundle,
	putSolutionReadme,
	syncSolution,
	updateSelectedSolutionAppSdks,
	updateSolutionAppSdks,
	updateSolution,
} from "./solutions";

beforeEach(() => {
	mockGet.mockReset();
	mockPost.mockReset();
	mockPatch.mockReset();
	mockPut.mockReset();
	mockDelete.mockReset();
	mockAuthFetch.mockReset();
});

describe("solutions service", () => {
	it("preserves missing permissions from ZIP and Git installs and from the worker", async () => {
		const missing = [{ id: "events:global", name: "Read and Write Events", scope: "Platform", changes: [] }];
		const error = { detail: { code: "solution_permissions_missing", missing_permissions: missing } };
		mockAuthFetch.mockResolvedValue(Response.json(error, { status: 403 }));
		mockPost.mockResolvedValue({ error });
		mockGet.mockResolvedValue({
			data: { status: "failed", result: { missing_permissions: missing } },
		});

		const file = new File(["zip"], "bundle.zip");
		await expect(installSolution({ file })).rejects.toMatchObject({ missing });
		await expect(installSolutionFromRepo({ repo_url: "https://example.test/solution.git" }))
			.rejects.toMatchObject({ missing });
		await expect(pollDeployJobToSolution("job")).rejects.toBeInstanceOf(SolutionPermissionError);
	});

	it("previews a workspace bundle as multipart content", async () => {
		mockAuthFetch.mockResolvedValue({
			ok: true,
			json: async () => ({ items: [] }),
		});

		await previewWorkspaceBundle(new File(["zip"], "bundle.zip"));

		expect(mockAuthFetch).toHaveBeenCalledWith(
			"/api/solutions/import-workspace/preview",
			expect.objectContaining({ method: "POST" }),
		);
	});

	it("enqueues reviewed workspace decisions", async () => {
		mockPost.mockResolvedValue({
			data: { job_id: "job-1", status: "queued", reused: false },
		});

		await importWorkspaceBundle({
			preview_token: "preview-1",
			decisions: [],
		});

		expect(mockPost).toHaveBeenCalledWith(
			"/api/solutions/import-workspace",
			{
				body: { preview_token: "preview-1", decisions: [] },
			},
		);
	});

	it("previews a workspace bundle from repository coordinates", async () => {
		mockPost.mockResolvedValue({
			data: { preview_token: "preview-2", items: [] },
		});

		const out = await previewWorkspaceBundleFromRepo({
			repo_url: "https://example.com/repo.git",
			git_ref: "main",
			repo_subpath: "packages/demo",
		});

		expect(mockPost).toHaveBeenCalledWith(
			"/api/solutions/import-workspace/preview-repo",
			{
				body: {
					repo_url: "https://example.com/repo.git",
					git_ref: "main",
					repo_subpath: "packages/demo",
					organization_id: null,
				},
			},
		);
		expect(out).toEqual({ preview_token: "preview-2", items: [] });
	});

	it("normalizes empty workspace repo coordinates to null", async () => {
		mockPost.mockResolvedValue({
			data: { preview_token: "preview-3", items: [] },
		});

		await previewWorkspaceBundleFromRepo({
			repo_url: "https://example.com/repo.git",
		});

		expect(mockPost).toHaveBeenCalledWith(
			"/api/solutions/import-workspace/preview-repo",
			{
				body: {
					repo_url: "https://example.com/repo.git",
					git_ref: null,
					repo_subpath: null,
					organization_id: null,
				},
			},
		);
	});
	it("lists solutions", async () => {
		mockGet.mockResolvedValue({ data: { solutions: [] } });

		const out = await listSolutions();

		expect(mockGet).toHaveBeenCalledWith("/api/solutions", {});
		expect(out).toEqual({ solutions: [] });
	});

	it("gets a solution by id", async () => {
		mockGet.mockResolvedValue({ data: { id: "sol-1", slug: "demo" } });

		const out = await getSolution("sol-1");

		expect(mockGet).toHaveBeenCalledWith("/api/solutions/{solution_id}", {
			params: { path: { solution_id: "sol-1" } },
		});
		expect(out.id).toBe("sol-1");
	});

	it("gets solution entities by id", async () => {
		mockGet.mockResolvedValue({
			data: { solution: { id: "sol-1" }, tables: [], configs: [] },
		});

		const out = await getSolutionEntities("sol-1");

		expect(mockGet).toHaveBeenCalledWith(
			"/api/solutions/{solution_id}/entities",
			{ params: { path: { solution_id: "sol-1" } } },
		);
		expect(out.solution.id).toBe("sol-1");
	});

	it("gets a solution readme by id", async () => {
		mockGet.mockResolvedValue({ data: { readme: "# Hello" } });

		const out = await getSolutionReadme("sol-1");

		expect(mockGet).toHaveBeenCalledWith(
			"/api/solutions/{solution_id}/readme",
			{ params: { path: { solution_id: "sol-1" } } },
		);
		expect(out.readme).toBe("# Hello");
	});

	it("puts a solution readme with the body", async () => {
		mockPut.mockResolvedValue({ data: { readme: "# Updated" } });

		const out = await putSolutionReadme("sol-1", "# Updated");

		expect(mockPut).toHaveBeenCalledWith(
			"/api/solutions/{solution_id}/readme",
			{
				params: { path: { solution_id: "sol-1" } },
				body: { readme: "# Updated" },
			},
		);
		expect(out.readme).toBe("# Updated");
	});

	it("clears a solution readme with null", async () => {
		mockPut.mockResolvedValue({ data: { readme: null } });

		const out = await putSolutionReadme("sol-1", null);

		expect(mockPut).toHaveBeenCalledWith(
			"/api/solutions/{solution_id}/readme",
			{
				params: { path: { solution_id: "sol-1" } },
				body: { readme: null },
			},
		);
		expect(out.readme).toBeNull();
	});

	it("updates a solution by id with the body", async () => {
		mockPatch.mockResolvedValue({ data: { id: "sol-1", name: "Renamed" } });

		await updateSolution("sol-1", { name: "Renamed" });

		expect(mockPatch).toHaveBeenCalledWith("/api/solutions/{solution_id}", {
			params: { path: { solution_id: "sol-1" } },
			body: { name: "Renamed" },
		});
	});

	it("deletes a solution by id with confirm slug", async () => {
		mockDelete.mockResolvedValue({ data: { solution_id: "sol-1" } });

		const out = await deleteSolution("sol-1", "my-solution");

		expect(mockDelete).toHaveBeenCalledWith(
			"/api/solutions/{solution_id}",
			{
				params: {
					path: { solution_id: "sol-1" },
					query: { confirm: "my-solution" },
				},
			},
		);
		expect(out.solution_id).toBe("sol-1");
	});

	it("forwards an AbortSignal", async () => {
		mockGet.mockResolvedValue({ data: { solutions: [] } });
		const controller = new AbortController();

		await listSolutions({ signal: controller.signal });

		expect(mockGet).toHaveBeenCalledWith("/api/solutions", {
			signal: controller.signal,
		});
	});

	it("throws on API errors", async () => {
		mockGet.mockResolvedValue({ error: { detail: "boom" } });

		await expect(listSolutions()).rejects.toThrow(/boom/);
	});

	it("syncs a solution by id", async () => {
		mockPost.mockResolvedValue({
			data: { job_id: "job-1", status: "queued", reused: false },
		});

		await expect(syncSolution("sol-1")).resolves.toEqual({
			job_id: "job-1",
			status: "queued",
			reused: false,
		});

		expect(mockPost).toHaveBeenCalledWith(
			"/api/solutions/{solution_id}/sync",
			{
				params: { path: { solution_id: "sol-1" } },
			},
		);
	});

	it("throws when sync fails", async () => {
		mockPost.mockResolvedValue({ error: { detail: "no remote" } });

		await expect(syncSolution("sol-1")).rejects.toThrow(/no remote/);
	});

	it("disconnects a solution without changing its installed entities", async () => {
		mockPatch.mockResolvedValue({ data: { id: "sol-1" } });

		await disconnectSolutionGit("sol-1");

		expect(mockPatch).toHaveBeenCalledWith("/api/solutions/{solution_id}", {
			params: { path: { solution_id: "sol-1" } },
			body: {
				git_connected: false,
				git_repo_url: null,
				repo_subpath: null,
				git_ref: null,
			},
		});
	});

	it("gets aggregate SDK status for a solution", async () => {
		mockGet.mockResolvedValue({
			data: {
				solution_id: "sol-1",
				sdk_status: "update_available",
				actionable_count: 2,
				apps: [],
			},
		});

		const out = await getSolutionSdkStatus("sol-1");

		expect(mockGet).toHaveBeenCalledWith(
			"/api/solutions/{solution_id}/sdk/status",
			{ params: { path: { solution_id: "sol-1" } } },
		);
		expect(out.sdk_status).toBe("update_available");
	});

	it("queues all actionable app SDK updates for a solution without git sync", async () => {
		mockPost.mockResolvedValue({
			data: {
				solution_id: "sol-1",
				accepted: [
					{
						application_id: "app-1",
						job_id: "job-1",
						status: "queued",
						reused: false,
					},
				],
				skipped: [],
			},
		});

		const out = await updateSolutionAppSdks("sol-1");

		expect(mockPost).toHaveBeenCalledWith(
			"/api/solutions/{solution_id}/sdk/update",
			{ params: { path: { solution_id: "sol-1" } } },
		);
		expect(out.accepted?.[0]?.application_id).toBe("app-1");
	});

	it("queues app SDK updates for selected solutions in one request", async () => {
		mockPost.mockResolvedValue({
			data: {
				accepted: [
					{
						application_id: "app-1",
						solution_id: "sol-1",
						job_id: "job-1",
						status: "queued",
						reused: false,
					},
				],
				skipped: [{ application_id: "app-2", reason: "current" }],
			},
		});

		const out = await updateSelectedSolutionAppSdks(["sol-1", "sol-2"]);

		expect(mockPost).toHaveBeenCalledWith("/api/solutions/sdk/update", {
			body: { solution_ids: ["sol-1", "sol-2"] },
		});
		expect(out.accepted?.[0]?.application_id).toBe("app-1");
		expect(out.skipped).toHaveLength(1);
	});

	it("previews a solution from a repo with the body", async () => {
		mockPost.mockResolvedValue({ data: { slug: "demo", tables: [] } });

		const body = {
			repo_url: "https://github.com/acme/demo",
			git_ref: "main",
			repo_subpath: "solutions/demo",
		};
		const out = await previewSolutionFromRepo(body);

		expect(mockPost).toHaveBeenCalledWith(
			"/api/solutions/install/preview-repo",
			{ body: { ...body, allow_sdk_access: true }, signal: undefined },
		);
		expect(out.slug).toBe("demo");
	});

	it("throws when repo preview fails", async () => {
		mockPost.mockResolvedValue({ error: { detail: "clone failed" } });

		await expect(
			previewSolutionFromRepo({ repo_url: "https://x" }),
		).rejects.toThrow(/clone failed/);
	});

	it("installs a solution from a repo, then polls the job to the solution", async () => {
		// Install is async: the POST returns 202 + a deploy_job_id; the service
		// polls the deploy job and resolves the installed Solution.
		mockPost.mockResolvedValue({ data: { deploy_job_id: "job-9" } });
		mockGet
			.mockResolvedValueOnce({
				data: {
					id: "job-9",
					status: "succeeded",
					result: { solution_id: "sol-9", slug: "demo" },
				},
			})
			.mockResolvedValueOnce({ data: { id: "sol-9", slug: "demo" } });

		const body = {
			repo_url: "https://github.com/acme/demo",
			git_ref: "v1.0.0",
		};
		const out = await installSolutionFromRepo(body);

		expect(mockPost).toHaveBeenCalledWith(
			"/api/solutions/install/from-repo",
			{
				body: { ...body, allow_sdk_access: true },
				signal: undefined,
			},
		);
		// Polled the job, then fetched the solution.
		expect(mockGet).toHaveBeenCalledWith(
			"/api/solutions/deploy-jobs/{job_id}",
			expect.objectContaining({ params: { path: { job_id: "job-9" } } }),
		);
		expect(out.id).toBe("sol-9");
	});

	it("throws when repo install fails", async () => {
		mockPost.mockResolvedValue({ error: { detail: "bad subpath" } });

		await expect(
			installSolutionFromRepo({ repo_url: "https://x" }),
		).rejects.toThrow(/bad subpath/);
	});

	it("forwards an AbortSignal to repo preview", async () => {
		mockPost.mockResolvedValue({ data: { slug: "demo" } });
		const controller = new AbortController();

		await previewSolutionFromRepo(
			{ repo_url: "https://x" },
			{ signal: controller.signal },
		);

		expect(mockPost).toHaveBeenCalledWith(
			"/api/solutions/install/preview-repo",
			{ body: { repo_url: "https://x", allow_sdk_access: true }, signal: controller.signal },
		);
	});

	it("previews an install with a multipart file", async () => {
		mockAuthFetch.mockResolvedValue({
			ok: true,
			json: () => Promise.resolve({ slug: "demo", tables: [] }),
		});
		const file = new File(["zip-bytes"], "demo.zip", {
			type: "application/zip",
		});

		const out = await previewInstall(file);

		expect(mockAuthFetch).toHaveBeenCalledTimes(1);
		const [url, init] = mockAuthFetch.mock.calls[0];
		expect(url).toBe("/api/solutions/install/preview");
		expect(init.method).toBe("POST");
		expect(init.body).toBeInstanceOf(FormData);
		expect((init.body as FormData).get("file")).toBe(file);
		expect(out.slug).toBe("demo");
	});

	it("previews with an organization_id form field when given", async () => {
		mockAuthFetch.mockResolvedValue({
			ok: true,
			json: () => Promise.resolve({ slug: "demo" }),
		});
		const file = new File(["zip-bytes"], "demo.zip", {
			type: "application/zip",
		});

		await previewInstall(file, { organizationId: "org-7" });

		const body = mockAuthFetch.mock.calls[0][1].body as FormData;
		expect(body.get("organization_id")).toBe("org-7");
	});

	// Install is async: the multipart POST returns 202 + deploy_job_id, then the
	// service polls the deploy job and resolves the installed Solution. This helper
	// mocks that two-step poll (job succeeded → solution fetch).
	function mockInstallPoll(jobId: string, solutionId: string) {
		mockAuthFetch.mockResolvedValue({
			ok: true,
			json: () => Promise.resolve({ deploy_job_id: jobId }),
		});
		mockGet
			.mockResolvedValueOnce({
				data: {
					id: jobId,
					status: "succeeded",
					result: { solution_id: solutionId, slug: "demo" },
				},
			})
			.mockResolvedValueOnce({ data: { id: solutionId, slug: "demo" } });
	}

	it("installs a solution with file, organization_id, and config_values", async () => {
		mockInstallPoll("job-2", "sol-2");
		const file = new File(["zip-bytes"], "demo.zip", {
			type: "application/zip",
		});

		const out = await installSolution({
			file,
			organizationId: "org-9",
			configValues: { api_key: "secret" },
		});

		expect(mockAuthFetch).toHaveBeenCalledTimes(1);
		const [url, init] = mockAuthFetch.mock.calls[0];
		expect(url).toBe("/api/solutions/install");
		expect(init.method).toBe("POST");
		const body = init.body as FormData;
		expect(body.get("file")).toBe(file);
		expect(body.get("organization_id")).toBe("org-9");
		expect(body.get("config_values")).toBe(
			JSON.stringify({ api_key: "secret" }),
		);
		expect(out.id).toBe("sol-2");
	});

	it("sends the explicit SDK access installer choice as multipart content", async () => {
		mockInstallPoll("job-sdk", "sol-sdk");
		await installSolution({
			file: new File(["zip-bytes"], "demo.zip", {
				type: "application/zip",
			}),
			allowSdkAccess: false,
		});

		const body = mockAuthFetch.mock.calls[0][1].body as FormData;
		expect(body.get("allow_sdk_access")).toBe("false");
	});

	it("installs with ?force=true when force is set", async () => {
		mockInstallPoll("job-4", "sol-4");
		const file = new File(["zip-bytes"], "demo.zip", {
			type: "application/zip",
		});

		await installSolution({ file, force: true });

		const [url] = mockAuthFetch.mock.calls[0];
		expect(url).toBe("/api/solutions/install?force=true");
	});

	it("installs with ?reactivate=true only when explicit reactivate is set", async () => {
		mockInstallPoll("job-5", "sol-5");
		const file = new File(["zip-bytes"], "demo.zip", {
			type: "application/zip",
		});

		await installSolution({ file, reactivate: true });

		const [url] = mockAuthFetch.mock.calls[0];
		expect(url).toBe("/api/solutions/install?reactivate=true");
	});

	it("preserves force and reactivate when both install flags are set", async () => {
		mockInstallPoll("job-6", "sol-6");
		const file = new File(["zip-bytes"], "demo.zip", {
			type: "application/zip",
		});

		await installSolution({ file, force: true, reactivate: true });

		const [url] = mockAuthFetch.mock.calls[0];
		expect(url).toBe("/api/solutions/install?force=true&reactivate=true");
	});

	it("installs globally with empty organization_id when none given", async () => {
		mockInstallPoll("job-3", "sol-3");
		const file = new File(["zip-bytes"], "demo.zip", {
			type: "application/zip",
		});

		await installSolution({ file });

		const body = mockAuthFetch.mock.calls[0][1].body as FormData;
		expect(body.get("organization_id")).toBe("");
		expect(body.get("config_values")).toBe("{}");
	});

	it("attaches the status and message when a build gate fails the job", async () => {
		// A build-gate refusal (collision, downgrade, git-connected, inactive) now
		// surfaces as a FAILED job; the poll re-raises it as a 409-flavored error so
		// the install flow's existing 409 branches keep working.
		mockAuthFetch.mockResolvedValue({
			ok: true,
			json: () => Promise.resolve({ deploy_job_id: "job-x" }),
		});
		mockGet.mockResolvedValueOnce({
			data: {
				id: "job-x",
				status: "failed",
				error: "bundle version 0.9.0 is older than installed 1.0.0",
			},
		});
		const file = new File(["zip-bytes"], "demo.zip", {
			type: "application/zip",
		});

		await expect(installSolution({ file })).rejects.toMatchObject({
			message: expect.stringContaining("older than installed"),
			status: 409,
		});
	});

	it("throws a synchronous 422 (wrong password / bad zip) before polling", async () => {
		mockAuthFetch.mockResolvedValue({
			ok: false,
			status: 422,
			statusText: "Unprocessable Entity",
			json: () =>
				Promise.resolve({ detail: "wrong password for this bundle" }),
		});
		const file = new File(["zip-bytes"], "demo.zip", {
			type: "application/zip",
		});

		await expect(installSolution({ file })).rejects.toMatchObject({
			status: 422,
		});
		// Fail-fast: the job is never polled.
		expect(mockGet).not.toHaveBeenCalled();
	});

	it("throws the server detail on a failed upload", async () => {
		mockAuthFetch.mockResolvedValue({
			ok: false,
			statusText: "Bad Request",
			json: () => Promise.resolve({ detail: "invalid zip" }),
		});
		const file = new File(["x"], "demo.zip");

		await expect(previewInstall(file)).rejects.toThrow(/invalid zip/);
	});
});

describe("exportSolution", () => {
	it("downloads the export zip and parses the server filename", async () => {
		const blob = new Blob(["zipbytes"], { type: "application/zip" });
		mockAuthFetch.mockResolvedValue({
			ok: true,
			headers: new Headers({
				"Content-Disposition":
					'attachment; filename="rtm-portal-0.9.0.zip"',
			}),
			blob: () => Promise.resolve(blob),
		});

		const { exportSolution } = await import("./solutions");
		const out = await exportSolution("sol-1");

		// POST, mode in query, body present (empty for shareable) — password
		// must never appear in the URL.
		expect(mockAuthFetch).toHaveBeenCalledWith(
			"/api/solutions/sol-1/export?mode=shareable",
			expect.objectContaining({ method: "POST", body: "{}" }),
		);
		expect(out.filename).toBe("rtm-portal-0.9.0.zip");
		expect(out.blob).toBe(blob);
	});

	it("sends the backup password in the body and content options in the URL", async () => {
		mockAuthFetch.mockResolvedValue({
			ok: true,
			headers: new Headers(),
			blob: () => Promise.resolve(new Blob([])),
		});

		const { exportSolution } = await import("./solutions");
		await exportSolution("sol-1", "full", "hunter2", {
			includeConfigs: true,
			includeFiles: true,
			includeTables: true,
		});

		const [url, options] = mockAuthFetch.mock.calls[0];
		expect(url).toBe(
			"/api/solutions/sol-1/export?mode=full&include_values=true&include_files=true&include_data=true",
		);
		expect(url).not.toContain("hunter2");
		expect(options.method).toBe("POST");
		expect(JSON.parse(options.body)).toEqual({ password: "hunter2" });
	});

	it("keeps the legacy boolean fourth argument as include_data", async () => {
		mockAuthFetch.mockResolvedValue({
			ok: true,
			headers: new Headers(),
			blob: () => Promise.resolve(new Blob([])),
		});

		const { exportSolution } = await import("./solutions");
		await exportSolution("sol-1", "full", "hunter2", true);

		const [url] = mockAuthFetch.mock.calls[0];
		expect(url).toBe(
			"/api/solutions/sol-1/export?mode=full&include_data=true",
		);
	});

	it("falls back to a generic filename without a disposition header", async () => {
		mockAuthFetch.mockResolvedValue({
			ok: true,
			headers: new Headers(),
			blob: () => Promise.resolve(new Blob([])),
		});

		const { exportSolution } = await import("./solutions");
		const out = await exportSolution("sol-1");

		expect(out.filename).toBe("solution-sol-1.zip");
	});

	it("surfaces the server detail on failure", async () => {
		mockAuthFetch.mockResolvedValue({
			ok: false,
			headers: new Headers(),
			json: () =>
				Promise.resolve({
					detail: "No stored bundle for this install",
				}),
		});

		const { exportSolution } = await import("./solutions");
		await expect(exportSolution("sol-1")).rejects.toThrow(
			"No stored bundle for this install",
		);
	});
});

describe("solution export jobs", () => {
	it("creates a backup export job with snake_case options in the body", async () => {
		mockPost.mockResolvedValue({
			data: { id: "job-1", solution_id: "sol-1", status: "pending" },
		});

		const out = await createSolutionExportJob("sol-1", {
			password: "hunter2",
			options: {
				includeConfigs: true,
				includeSecrets: true,
				includeTables: false,
				includeFiles: true,
			},
		});

		expect(mockPost).toHaveBeenCalledWith(
			"/api/solutions/{solution_id}/export-jobs",
			{
				params: { path: { solution_id: "sol-1" } },
				body: {
					options: {
						include_configs: true,
						include_secrets: true,
						include_tables: false,
						include_files: true,
						password: "hunter2",
					},
				},
			},
		);
		expect(out.id).toBe("job-1");
	});

	it("lists export jobs for a solution", async () => {
		mockGet.mockResolvedValue({ data: { jobs: [{ id: "job-1" }] } });

		const out = await listSolutionExportJobs("sol-1");

		expect(mockGet).toHaveBeenCalledWith(
			"/api/solutions/{solution_id}/export-jobs",
			{ params: { path: { solution_id: "sol-1" } } },
		);
		expect(out.jobs?.[0].id).toBe("job-1");
	});

	it("gets a single export job", async () => {
		mockGet.mockResolvedValue({ data: { id: "job-1" } });

		const out = await getSolutionExportJob("job-1");

		expect(mockGet).toHaveBeenCalledWith(
			"/api/solutions/export-jobs/{job_id}",
			{ params: { path: { job_id: "job-1" } } },
		);
		expect(out.id).toBe("job-1");
	});

	it("starts a native backup download without buffering artifact bytes", async () => {
		mockAuthFetch.mockResolvedValue({
			ok: true,
			headers: new Headers(),
			blob: () => {
				throw new Error("a backup must not be buffered as a Blob");
			},
		});
		const anchors: HTMLAnchorElement[] = [];
		const click = vi
			.spyOn(HTMLAnchorElement.prototype, "click")
			.mockImplementation(function (this: HTMLAnchorElement) {
				anchors.push(this);
			});
		mockPost.mockResolvedValue({
			data: {
				url: "https://storage.test/backup.zip?signed=yes",
				filename: "backup.zip",
				expires_in: 600,
			},
		});
		try {
			await downloadSolutionExportJob("job-1");
			expect(mockPost).toHaveBeenCalledWith(
				"/api/solutions/export-jobs/{job_id}/download-link",
				{ params: { path: { job_id: "job-1" } }, signal: undefined },
			);
			expect(mockAuthFetch).not.toHaveBeenCalled();
			expect(click).toHaveBeenCalledOnce();
			expect(anchors[0].href).toBe(
				"https://storage.test/backup.zip?signed=yes",
			);
			expect(anchors[0].download).toBe("backup.zip");
			expect(document.body.contains(anchors[0])).toBe(false);
		} finally {
			click.mockRestore();
		}
	});

	it("does not start a native download when authorization or expiry validation fails", async () => {
		mockPost.mockResolvedValue({
			error: { detail: "Export job is not downloadable" },
		});
		const click = vi
			.spyOn(HTMLAnchorElement.prototype, "click")
			.mockImplementation(() => {});
		try {
			await expect(downloadSolutionExportJob("expired")).rejects.toThrow(
				"Export job is not downloadable",
			);
			expect(click).not.toHaveBeenCalled();
		} finally {
			click.mockRestore();
		}
	});
});

it("loads private sources in the explicit target scope", async () => {
	mockGet.mockResolvedValue({ data: { sources: [] } });
	await getSolutionGitSources(null);
	await getSolutionGitSources("org");
	await getSolutionGitSources(undefined);
	expect(mockGet.mock.calls).toEqual([
		[
			"/api/solutions/git-sources",
			{ params: { query: { organization_id: "" } } },
		],
		[
			"/api/solutions/git-sources",
			{ params: { query: { organization_id: "org" } } },
		],
		["/api/solutions/git-sources", { params: { query: {} } }],
	]);
});

it("forwards the explicit private binding for workspace snapshots", async () => {
	mockPost.mockResolvedValue({
		data: { preview_token: "preview", items: [] },
	});
	await previewWorkspaceBundleFromRepo({
		repo_url: "https://github.com/acme/private",
		git_source_id: "source",
		organization_id: "org",
	});
	expect(mockPost).toHaveBeenCalledWith(
		"/api/solutions/import-workspace/preview-repo",
		{
			body: {
				repo_url: "https://github.com/acme/private",
				git_source_id: "source",
				organization_id: "org",
				repo_subpath: null,
				git_ref: null,
			},
		},
	);
});
