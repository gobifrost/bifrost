import type { ReactNode } from "react";
import { motion, useReducedMotion } from "framer-motion";

import { Logo } from "@/components/branding/Logo";
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
} from "@/components/ui/card";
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
	const reducedMotion = useReducedMotion();

	return (
		<div className="min-h-svh flex items-center justify-center bg-background px-4 py-8">
			<motion.div
				initial={reducedMotion ? false : { opacity: 0, y: 4 }}
				animate={{ opacity: 1, y: 0 }}
				transition={{
					duration: reducedMotion ? 0 : 0.36,
					ease: "easeOut",
				}}
				className="w-full max-w-md"
			>
				<Card className="rounded-[var(--bf-radius-feature)] border-border shadow-none">
					<CardHeader className="text-center space-y-4 pb-2">
						<motion.div
							initial={reducedMotion ? false : { opacity: 0 }}
							animate={{ opacity: 1 }}
							transition={{ duration: reducedMotion ? 0 : 0.22 }}
							className="flex justify-center"
						>
							{branding?.logo ? (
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
							)}
						</motion.div>
						<div className="space-y-1">
							<h1 className="font-display text-2xl font-semibold tracking-tight break-words">
								{title}
							</h1>
							<CardDescription className="text-base">
								{description}
							</CardDescription>
						</div>
					</CardHeader>
					<CardContent>{children}</CardContent>
				</Card>
			</motion.div>
		</div>
	);
}
