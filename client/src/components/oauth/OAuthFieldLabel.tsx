import { useState } from "react";
import { CircleHelp } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import {
	Tooltip,
	TooltipContent,
	TooltipTrigger,
} from "@/components/ui/tooltip";

interface OAuthFieldLabelProps {
	htmlFor?: string;
	children: string;
	help: string;
}

export function OAuthFieldLabel({
	htmlFor,
	children,
	help,
}: OAuthFieldLabelProps) {
	return (
		<div className="flex min-w-0 items-center gap-0.5">
			{htmlFor ? (
				<Label htmlFor={htmlFor}>{children}</Label>
			) : (
				<span className="text-sm font-medium">{children}</span>
			)}
			<OAuthFieldHelp field={children.replace(/ \*$/, "")} help={help} />
		</div>
	);
}

export function OAuthFieldHelp({
	field,
	help,
}: {
	field: string;
	help: string;
}) {
	const [open, setOpen] = useState(false);
	return (
		<Tooltip open={open} onOpenChange={setOpen}>
			<TooltipTrigger asChild>
				<Button
					type="button"
					variant="ghost"
					size="icon-xs"
					className="-my-0.5"
					onClick={(event) => {
						// Allow touch users to open the same help shown on hover and focus.
						event.preventDefault();
						setOpen(true);
					}}
				>
					<CircleHelp
						aria-hidden="true"
						className="size-3.5 text-muted-foreground"
					/>
					<span className="sr-only">Help for {field}</span>
				</Button>
			</TooltipTrigger>
			<TooltipContent sideOffset={5} collisionPadding={12}>
				{help}
			</TooltipContent>
		</Tooltip>
	);
}
