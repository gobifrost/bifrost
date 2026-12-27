import {
	Hash,
	Mail,
	MessagesSquare,
	Phone,
	Send,
	Ticket,
	UsersRound,
} from "lucide-react";
import { DiscordIcon } from "@/components/icons/DiscordIcon";
import { Github } from "@/components/icons/GithubIcon";
import type { ConversationSummary } from "@/hooks/useChat";
import { cn } from "@/lib/utils";

const icons = {
	discord: DiscordIcon,
	github: Github,
	teams: UsersRound,
	slack: Hash,
	telegram: Send,
	chat: MessagesSquare,
	channel: Hash,
	mail: Mail,
	phone: Phone,
	ticket: Ticket,
};

const tones = {
	blue: "text-info",
	purple: "text-power",
	teal: "text-primary",
	green: "text-success",
	amber: "text-warning",
};

type SourceProps = Pick<
	ConversationSummary,
	"source_icon" | "source_color" | "source_label"
>;

export function ChatSource({ source }: { source: SourceProps }) {
	const Icon = icons[source.source_icon ?? "chat"];
	return (
		<span className="flex min-w-0 items-center gap-1.5 text-xs leading-5 text-muted-foreground">
			<span
				className={cn(
					"flex min-w-0 items-center gap-1 font-medium",
					tones[source.source_color ?? "blue"],
				)}
			>
				<Icon aria-hidden="true" className="size-3.5 shrink-0" />
				<span className="truncate">
					{source.source_label || "External Chat"}
				</span>
			</span>
			<span aria-hidden="true">·</span>
			<span className="shrink-0">Read Only</span>
		</span>
	);
}
