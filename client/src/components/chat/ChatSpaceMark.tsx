import { Folder, GitPullRequest, Headset } from "lucide-react";
import { cn } from "@/lib/utils";
import type { ChatSpace } from "./useChatSpaces";

const appearances = {
	folder: { Icon: Folder, tone: "text-primary" },
	development: { Icon: GitPullRequest, tone: "text-power" },
	service: { Icon: Headset, tone: "text-primary" },
} as const;

export function ChatSpaceMark({
	appearance = "folder",
	className,
}: {
	appearance?: ChatSpace["appearance"];
	className?: string;
}) {
	const { Icon, tone } = appearances[appearance];
	return (
		<Icon
			aria-hidden="true"
			className={cn("size-4 shrink-0", tone, className)}
		/>
	);
}
