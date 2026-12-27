export const isMagicLinkEntry = window.location.pathname === "/auth/magic-link";
const fragment = isMagicLinkEntry ? window.location.hash : "";

if (fragment) {
	// Scrub the credential before App initializes its browser router.
	window.history.replaceState(
		window.history.state,
		"",
		window.location.pathname + window.location.search,
	);
}

export const magicLinkCredential = /^#token=([A-Za-z0-9_-]+)$/.exec(
	fragment,
)?.[1];
