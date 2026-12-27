import { describe, expect, it } from "vitest";
import { cleanInputMapping } from "./input-mapping";

describe("cleanInputMapping", () => {
	it("drops unset entries but keeps falsy values the user chose", () => {
		expect(
			cleanInputMapping({ a: "", b: null, c: undefined, d: 0, e: false }),
		).toEqual({ d: 0, e: false });
	});

	it("returns undefined when nothing is mapped", () => {
		expect(cleanInputMapping({ a: "", b: null })).toBeUndefined();
	});
});
