import type { ReactNode } from "react";
import { motion, useReducedMotion } from "framer-motion";

import { Card, CardContent, CardHeader } from "@/components/ui/card";

/** The centered, fading-in card that sign-in and first-time setup share. */
export function AuthCard({
	logo,
	heading,
	children,
}: {
	logo: ReactNode;
	heading: ReactNode;
	children: ReactNode;
}) {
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
							{logo}
						</motion.div>
						<div className="space-y-1">{heading}</div>
					</CardHeader>
					<CardContent>{children}</CardContent>
				</Card>
			</motion.div>
		</div>
	);
}
