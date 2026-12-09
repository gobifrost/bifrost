import { useEffect, useState } from "react";

import { SignInCard } from "@/components/auth/SignInCard";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import type { components } from "@/lib/v1";

export function MagicLink({ token }: { token?: string }) {
	const [displayName, setDisplayName] = useState<string | null>(null);
	const [isSubmitting, setIsSubmitting] = useState(false);
	const [failed, setFailed] = useState(false);

	useEffect(() => {
		if (!token) return;
		const controller = new AbortController();

		async function loadDisplayName() {
			try {
				const response = await fetch("/auth/magic-link/presentation", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({ token }),
					signal: controller.signal,
				});
				if (response.ok) {
					const label: components["schemas"]["MagicLoginPresentation"] =
						await response.json();
					if (!controller.signal.aborted)
						setDisplayName(label.display_name);
				}
			} catch {
				// A display-only lookup does not gate confirmation.
			}
		}

		void loadDisplayName();
		return () => controller.abort();
	}, [token]);

	async function confirm() {
		if (!token || failed || isSubmitting) return;
		setIsSubmitting(true);

		try {
			const response = await fetch("/auth/magic-link/redeem", {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: JSON.stringify({ token }),
			});
			if (!response.ok) throw new Error("Sign-in link is unavailable");
			const result: components["schemas"]["MagicLoginRedeemResponse"] =
				await response.json();
			const path = result.redirect_path;
			const target = new URL(path, window.location.origin);
			if (
				!path.startsWith("/") ||
				path.startsWith("//") ||
				path.startsWith("/\\") ||
				target.origin !== window.location.origin
			) {
				throw new Error("Sign-in destination is unavailable");
			}
			window.location.replace(target.href);
		} catch {
			setFailed(true);
			setIsSubmitting(false);
		}
	}

	return (
		<SignInCard description="Confirm to sign in to your account.">
			{!token || failed ? (
				<Alert variant="destructive">
					<AlertDescription>
						This sign-in link is unavailable. Ask the sender for a
						new link.
					</AlertDescription>
				</Alert>
			) : (
				<Button
					type="button"
					size="lg"
					className="w-full h-auto min-h-11 whitespace-normal break-words"
					disabled={isSubmitting}
					onClick={() => void confirm()}
				>
					{isSubmitting
						? "Signing You In…"
						: `Continue to ${displayName || "Bifrost"}`}
				</Button>
			)}
		</SignInCard>
	);
}
