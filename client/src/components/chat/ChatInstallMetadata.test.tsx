import { render } from "@testing-library/react";
import { expect, it } from "vitest";
import { ChatInstallMetadata } from "./ChatInstallMetadata";

it("registers the Chat app while mounted and restores the host viewport on exit", () => {
	const viewport = document.createElement("meta");
	viewport.name = "viewport";
	viewport.content = "width=device-width";
	document.head.append(viewport);
	try {
		const { unmount } = render(<ChatInstallMetadata />);
		expect(document.querySelector('link[rel="manifest"]')).toHaveAttribute(
			"href",
			"/chat-app/manifest.webmanifest",
		);
		expect(viewport.content).toContain(
			"interactive-widget=resizes-content",
		);
		expect(document.querySelector('meta[name="theme-color"]')).toBeTruthy();
		unmount();
		expect(viewport.content).toBe("width=device-width");
		expect(document.querySelector('link[rel="manifest"]')).toBeNull();
		expect(document.querySelector('meta[name="theme-color"]')).toBeNull();
	} finally {
		viewport.remove();
	}
});
