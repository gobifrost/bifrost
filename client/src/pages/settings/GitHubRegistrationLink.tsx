import { useEffect, useState } from "react";
import { ArrowUpRight } from "lucide-react";
import type { GitAppSetup } from "@/services/githubGitApp";

const settingsHelp =
	"https://docs.github.com/en/apps/maintaining-github-apps/modifying-a-github-app-registration#navigating-to-your-github-app-settings";
const deletionHelp =
	"https://docs.github.com/en/apps/maintaining-github-apps/deleting-a-github-app";

// Legacy registrations only kept the public slug and numeric identity. Never
// infer ownership from an installation, which can belong to another account.
async function publicSettingsUrl(setup: GitAppSetup, signal: AbortSignal) {
	const slug = setup.install_url?.match(
		/^https:\/\/github\.com\/apps\/([A-Za-z0-9_-]+)\/installations\/new$/,
	)?.[1];
	if (!slug || !setup.app_id) return null;
	const result = await fetch("https://api.github.com/apps/" + slug, {
		credentials: "omit",
		referrerPolicy: "no-referrer",
		redirect: "error",
		signal,
	});
	if (!result.ok) return null;
	const app = await result.json();
	if (app?.id !== setup.app_id || app.slug !== slug) return null;
	if (app.owner?.type === "User")
		return "https://github.com/settings/apps/" + slug;
	if (
		app.owner?.type === "Organization" &&
		typeof app.owner.login === "string" &&
		/^[A-Za-z0-9][A-Za-z0-9-]{0,38}$/.test(app.owner.login)
	) {
		return (
			"https://github.com/organizations/" +
			app.owner.login +
			"/settings/apps/" +
			slug
		);
	}
	return null;
}

export function GitHubRegistrationLink({
	setup,
	removal = false,
}: {
	setup: GitAppSetup;
	removal?: boolean;
}) {
	const [result, setResult] = useState<{ id: string; url: string | null }>();
	useEffect(() => {
		if (setup.app_settings_url) return;
		const controller = new AbortController();
		const timer = window.setTimeout(() => controller.abort(), 6000);
		let active = true;
		void publicSettingsUrl(setup, controller.signal)
			.catch(() => null)
			.then((url) => {
				if (active) setResult({ id: setup.setup_id, url });
			})
			.finally(() => window.clearTimeout(timer));
		return () => {
			active = false;
			window.clearTimeout(timer);
			controller.abort();
		};
	}, [setup]);
	const url =
		setup.app_settings_url ??
		(result?.id === setup.setup_id ? result.url : undefined);
	if (url === undefined)
		return <span role="status">Finding App settings…</span>;
	const help = removal ? deletionHelp : settingsHelp;
	return (
		<a
			className="inline-flex items-center gap-1 text-primary underline underline-offset-4"
			href={url ?? help}
			target="_blank"
			rel="noreferrer"
		>
			{url
				? "Open App Settings on GitHub"
				: removal
					? "How to Delete a GitHub App"
					: "How to Find App Settings on GitHub"}
			<ArrowUpRight className="size-4" aria-hidden="true" />
		</a>
	);
}
