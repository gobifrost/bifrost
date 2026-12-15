import { useId, type ReactNode } from "react";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { GitHubHelp } from "./GitHubHelp";

export function GitHubTokenSwitch({
	checked,
	disabled,
	onCheckedChange,
	children,
}: {
	checked: boolean;
	disabled: boolean;
	onCheckedChange: (checked: boolean) => void;
	children: ReactNode;
}) {
	const id = useId();
	return (
		<div className="flex items-center gap-3 border-b pb-3">
			<Switch
				id={id}
				checked={checked}
				disabled={disabled}
				onCheckedChange={onCheckedChange}
			/>
			<Label htmlFor={id}>Use a Personal Access Token</Label>
			<GitHubHelp label="About Personal Access Tokens">
				{children}
			</GitHubHelp>
		</div>
	);
}
