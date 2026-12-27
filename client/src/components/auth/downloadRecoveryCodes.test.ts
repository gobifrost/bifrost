import { afterEach, expect, it, vi } from "vitest";

import { downloadRecoveryCodes } from "./downloadRecoveryCodes";

afterEach(() => {
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
});

it("downloads every code as a text file and releases the file URL", async () => {
	const createObjectURL = vi.fn<(blob: Blob) => string>(() => "blob:codes");
	const revokeObjectURL = vi.fn();
	vi.stubGlobal(
		"URL",
		Object.assign(class extends URL {}, {
			createObjectURL,
			revokeObjectURL,
		}),
	);
	let downloaded: { href: string; name: string } | undefined;
	vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
		function (this: HTMLAnchorElement) {
			downloaded = { href: this.href, name: this.download };
		},
	);

	downloadRecoveryCodes(["aaaa-1111", "bbbb-2222"]);

	expect(downloaded).toEqual({
		href: "blob:codes",
		name: "bifrost-recovery-codes.txt",
	});
	expect(await createObjectURL.mock.calls[0]![0].text()).toContain(
		"\n\naaaa-1111\nbbbb-2222\n\nKeep these codes in a secure location.\n",
	);
	expect(revokeObjectURL).toHaveBeenCalledWith("blob:codes");
});
