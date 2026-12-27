/**
 * App Builder Runtime Store
 *
 * Zustand store holding which app is mounted and whether it is a preview, so
 * app-code navigation can build URLs under the app's base path.
 */

import { isAppFrame } from "@/lib/auth-token";
import { create } from "zustand";

/**
 * App Builder runtime state
 */
interface AppBuilderState {
	// App context (for navigation URL construction)
	appSlug: string | null;
	isPreview: boolean;
	setAppContext: (slug: string, isPreview: boolean) => void;
	getBasePath: () => string;
}

export const useAppBuilderStore = create<AppBuilderState>()((set, get) => ({
	appSlug: null,
	isPreview: false,

	setAppContext: (slug, isPreview) => set({ appSlug: slug, isPreview }),
	getBasePath: () => {
		const { appSlug, isPreview } = get();
		if (!appSlug) return "/apps";
		return isPreview
			? `/apps/${appSlug}/preview`
			: `${isAppFrame() ? "/embedded" : ""}/apps/${appSlug}`;
	},
}));
