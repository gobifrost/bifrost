const KEY_PREFIX = "bifrost:app-launch-session:";

/** Stable per-tab launch identity; it deliberately disappears when the tab closes. */
export function appLaunchSessionId(appId: string): string {
	const key = `${KEY_PREFIX}${appId}`;
	const existing = sessionStorage.getItem(key);
	if (existing) return existing;
	const value = crypto.randomUUID();
	sessionStorage.setItem(key, value);
	return value;
}
