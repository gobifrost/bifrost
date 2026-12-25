import { TriangleAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
	Tooltip,
	TooltipContent,
	TooltipTrigger,
} from "@/components/ui/tooltip";

export function GitHubRepairButton({
	label,
	disabled,
	onClick,
}: {
	label: string;
	disabled: boolean;
	onClick: () => void;
}) {
	return (
		<Tooltip>
			<TooltipTrigger asChild>
				<Button
					aria-label={label}
					variant="ghost"
					size="icon-sm"
					className="size-9 shrink-0"
					disabled={disabled}
					onClick={onClick}
				>
					<TriangleAlert
						className="size-4.5 text-warning"
						aria-hidden="true"
					/>
				</Button>
			</TooltipTrigger>
			<TooltipContent side="left" sideOffset={4}>
				{label}
			</TooltipContent>
		</Tooltip>
	);
}
