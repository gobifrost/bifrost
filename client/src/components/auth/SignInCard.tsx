import type { ReactNode } from "react";

import { AuthCard } from "@/components/auth/AuthCard";
import { Logo } from "@/components/branding/Logo";
import { CardDescription } from "@/components/ui/card";
import { useApplicationName } from "@/lib/applicationName";

export function SignInCard({
	description,
	children,
	branding,
}: {
	description: ReactNode;
	children: ReactNode;
	branding?: { name: string; logo?: string };
}) {
	const platformName = useApplicationName();
	const title = branding?.name ?? platformName;

	return (
		<AuthCard
			logo={
				branding?.logo ? (
					<img
						src={branding.logo}
						className="h-16 w-16 object-contain"
						alt={title}
					/>
				) : (
					<Logo
						type="square"
						className="h-16 w-16"
						alt={platformName}
					/>
				)
			}
			heading={
				<>
					<h1 className="font-display text-2xl font-semibold tracking-tight break-words">
						{title}
					</h1>
					<CardDescription className="text-base">
						{description}
					</CardDescription>
				</>
			}
		>
			{children}
		</AuthCard>
	);
}
