import { beforeEach, expect, it, vi } from "vitest";
import { authFetch } from "@/lib/api-client";
import { fileService } from "./fileService";

vi.mock("@/lib/api-client", () => ({ authFetch: vi.fn() }));

beforeEach(() => {
	vi.resetAllMocks();
});

it("preserves an HTTP failure status when reading an editor file", async () => {
	vi.mocked(authFetch).mockResolvedValue(new Response(null, { status: 404 }));
	await expect(fileService.readFile("removed.txt")).rejects.toMatchObject({ statusCode: 404 });
});

it("sends the create-only precondition for a new file", async () => {
	vi.mocked(authFetch).mockResolvedValue(Response.json({ content: "" }));
	await fileService.writeFile("new.txt", "", "utf-8", undefined, false, undefined, undefined, undefined, undefined, true);
	const [, options] = vi.mocked(authFetch).mock.calls[0];
	expect(JSON.parse(options?.body as string)).toMatchObject({ path: "new.txt", create_only: true });
});
