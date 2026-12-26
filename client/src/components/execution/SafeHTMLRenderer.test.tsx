/**
 * @vitest-environment jsdom
 *
 * Component tests for SafeHTMLRenderer.
 *
 * Critical behaviours: HTML content ends up in the DOM; DOMPurify strips
 * dangerous event handlers we explicitly FORBID; the "Open" button delegates
 * to window.open.
 *
 * NOTE: this file pins the jsdom environment instead of the suite-wide
 * happy-dom. SafeHTMLRenderer sanitises with DOMPurify in `WHOLE_DOCUMENT`
 * mode; dompurify >= 3.4.8 hoists nodes via `document.insertBefore`, which
 * happy-dom rejects with "Only one element on document allowed" because its
 * HTMLDocument forbids inserting a second element into a populated document.
 * jsdom (the reference DOM) handles WHOLE_DOCUMENT correctly, so the component
 * — which is correct in real browsers — can be exercised faithfully here.
 * Downgrading dompurify below 3.4.8 is not an option: 3.4.8 carries the
 * GHSA-hpcv-96wg-7vj8 realm-safety / mXSS hardening.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { renderWithProviders, screen } from "@/test-utils";
import { SafeHTMLRenderer } from "./SafeHTMLRenderer";

describe("SafeHTMLRenderer — rendering", () => {
	it("renders sanitised markup into the DOM", () => {
		const { container } = renderWithProviders(
			<SafeHTMLRenderer html="<p><strong>Hello</strong> world</p>" />,
		);
		expect(frameDocument(container).querySelector("strong")?.textContent).toBe("Hello");
		expect(frameDocument(container).body.textContent).toContain("world");
	});

	it("strips forbidden inline event handlers (onmouseover)", () => {
		const { container } = renderWithProviders(
			<SafeHTMLRenderer html='<p onmouseover="alert(1)">hover me</p>' />,
		);
		const p = frameDocument(container).querySelector("p");
		expect(p).not.toBeNull();
		expect(p?.getAttribute("onmouseover")).toBeNull();
		expect(p?.textContent).toBe("hover me");
	});

	it.each(["reports/summary.html", "page2.html", "../index.html", "#totals"])(
		"keeps the relative link %s",
		(href) => {
			const { container } = renderWithProviders(
				<SafeHTMLRenderer html={`<a href="${href}">open</a>`} />,
			);
			expect(
				frameDocument(container).querySelector("a")?.getAttribute("href"),
			).toBe(href);
		},
	);

	it("still removes a script link", () => {
		const { container } = renderWithProviders(
			<SafeHTMLRenderer html='<a href="javascript:alert(1)">open</a>' />,
		);
		expect(
			frameDocument(container).querySelector("a")?.hasAttribute("href"),
		).toBe(false);
	});

	it("extracts body content when passed a full HTML document", () => {
		const html = "<!DOCTYPE html><html><head><title>T</title></head><body><h1>Hi</h1></body></html>";
		const { container } = renderWithProviders(
			<SafeHTMLRenderer html={html} />,
		);
		expect(frameDocument(container).querySelector("h1")?.textContent).toBe("Hi");
	});
});

describe("SafeHTMLRenderer — open in new window", () => {
	let openSpy: ReturnType<typeof vi.spyOn>;

	beforeEach(() => {
		openSpy = vi.spyOn(window, "open").mockReturnValue({
			document: document.implementation.createHTMLDocument(""),
			// eslint-disable-next-line @typescript-eslint/no-explicit-any
		} as any);
	});

	afterEach(() => {
		openSpy.mockRestore();
	});

	it("calls window.open when the Open button is clicked", async () => {
		const { user } = renderWithProviders(
			<SafeHTMLRenderer html="<p>hi</p>" />,
		);
		await user.click(screen.getByRole("button", { name: /open/i }));
		expect(openSpy).toHaveBeenCalledWith("", "_blank");
	});
});


it("explains blocked popups and retains the inline result", async () => {
	const open = vi.spyOn(window, "open").mockReturnValue(null);
	try {
		const { user } = renderWithProviders(<SafeHTMLRenderer html="<p>Retained result</p>" title="Workflow result" />);
		await user.click(screen.getByRole("button", { name: "Open full result" }));
		expect(screen.getByRole("alert")).toHaveTextContent("new window was blocked");
		expect(screen.getByTitle("Workflow result")).toHaveAttribute("srcdoc", expect.stringContaining("Retained result"));
	} finally { open.mockRestore(); }
});


function frameDocument(container: HTMLElement) {
	const frame = container.querySelector("iframe");
	expect(frame).toHaveAttribute("sandbox", "allow-scripts");
	return new DOMParser().parseFromString(frame?.srcdoc ?? "", "text/html");
}

it("keeps report CSS out of the application document", () => {
	const { container } = renderWithProviders(<SafeHTMLRenderer html="<style>body{display:none}</style><p>Report</p>" />);
	expect(container.querySelector("style")).toBeNull();
	expect(frameDocument(container).querySelector("style")?.textContent).toBeTruthy();
});
