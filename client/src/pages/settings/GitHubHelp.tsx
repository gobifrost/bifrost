import type { ReactNode } from "react";
import { Info } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
	Popover,
	PopoverContent,
	PopoverTrigger,
} from "@/components/ui/popover";

export function GitHubHelp({
	label,
	children,
}: {
	label: string;
	children: ReactNode;
}) {
	return (
		<Popover>
			<PopoverTrigger asChild>
				<Button
					type="button"
					variant="ghost"
					size="icon-sm"
					className="shrink-0"
					aria-label={label}
				>
					<Info
						aria-hidden="true"
						className="text-muted-foreground"
					/>
				</Button>
			</PopoverTrigger>
			<PopoverContent
				align="start"
				collisionPadding={16}
				className="max-w-[calc(100vw-2rem)]"
			>
				{children}
			</PopoverContent>
		</Popover>
	);
}
