import type { ReactNode } from "react";
import { LogOut, Settings } from "lucide-react";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import {
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuLabel,
	DropdownMenuSeparator,
} from "@/components/ui/dropdown-menu";
import { VersionMenuItem } from "./VersionMenuItem";

export function AccountMenuContent({
	name,
	email,
	initials,
	avatarUrl,
	onSettings,
	onLogout,
	showVersion = true,
	children,
}: {
	name: string;
	email: string;
	initials: string;
	avatarUrl?: string | null;
	onSettings: () => void;
	onLogout: () => void;
	showVersion?: boolean;
	children?: ReactNode;
}) {
	return (
		<DropdownMenuContent align="end" collisionPadding={16} className="w-68">
			<DropdownMenuLabel>
				<div className="flex items-center gap-2.5 py-1.5">
					<Avatar
						data-pii
						data-pii-avatar
						className="size-8 shrink-0"
					>
						<AvatarImage src={avatarUrl || undefined} />
						<AvatarFallback>{initials}</AvatarFallback>
					</Avatar>
					<div className="min-w-0 space-y-0.5 [overflow-wrap:anywhere]">
						<p
							data-pii
							className="text-sm font-medium text-foreground"
						>
							{name}
						</p>
						<p
							data-pii
							className="text-xs font-normal text-muted-foreground"
						>
							{email}
						</p>
					</div>
				</div>
			</DropdownMenuLabel>
			<DropdownMenuSeparator />
			<DropdownMenuItem onSelect={onSettings}>
				<Settings aria-hidden="true" className="size-4" />
				Settings
			</DropdownMenuItem>
			{children}
			<DropdownMenuSeparator />
			<div className="flex items-center justify-between gap-2">
				<DropdownMenuItem
					variant="destructive"
					className="shrink-0"
					onSelect={onLogout}
				>
					<LogOut aria-hidden="true" className="size-4" />
					Log Out
				</DropdownMenuItem>
				{showVersion && <VersionMenuItem />}
			</div>
		</DropdownMenuContent>
	);
}
