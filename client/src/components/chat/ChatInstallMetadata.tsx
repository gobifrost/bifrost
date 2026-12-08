import { useEffect } from "react";

/** Scope installation and mobile viewport preferences to the Chat route. */
export function ChatInstallMetadata() {
	useEffect(() => {
		const viewport = document.querySelector<HTMLMetaElement>(
			'meta[name="viewport"]',
		);
		const original = viewport?.content;
		if (viewport)
			viewport.content =
				"width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content";
		const manifest = document.createElement("link");
		manifest.rel = "manifest";
		manifest.href = "/chat-app/manifest.webmanifest";
		const icon = document.createElement("link");
		icon.rel = "apple-touch-icon";
		icon.href = "/chat-app/icon-192.png";
		const chrome = document.createElement("meta");
		chrome.name = "theme-color";
		const matchChrome = () => {
			chrome.content = getComputedStyle(document.body).backgroundColor;
		};
		matchChrome();
		const observer = new MutationObserver(matchChrome);
		observer.observe(document.documentElement, {
			attributes: true,
			attributeFilter: ["class", "data-theme"],
		});
		document.head.append(manifest, icon, chrome);
		return () => {
			observer.disconnect();
			manifest.remove();
			icon.remove();
			chrome.remove();
			if (viewport && original !== undefined) viewport.content = original;
		};
	}, []);
	return null;
}
