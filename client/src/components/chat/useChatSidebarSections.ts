import { useState } from "react";

const preferenceKey = "bifrost.chat-sidebar-sections.v1";

function readRecentsPreference() {
	try {
		const value = JSON.parse(localStorage.getItem(preferenceKey) ?? "null");
		return typeof value?.recents === "boolean" ? value.recents : true;
	} catch {
		return true;
	}
}

export function useChatSidebarSections() {
	const [recentsOpen, setRecentsOpen] = useState<boolean>(
		readRecentsPreference,
	);

	function toggleRecents() {
		setRecentsOpen((current: boolean) => {
			const next = !current;
			try {
				localStorage.setItem(
					preferenceKey,
					JSON.stringify({ recents: next }),
				);
			} catch {
				// Keep the preference for this open sidebar when storage is unavailable.
			}
			return next;
		});
	}

	return { recentsOpen, toggleRecents };
}
