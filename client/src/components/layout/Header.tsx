import { usePresentationStore } from "@/stores/presentationStore";
import { AccountMenuSub } from "./AccountMenuSub";
import { AccountMenuContent } from "./AccountMenuContent";
import { Suspense, useState, useRef, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import {
	ChevronDown,
	Eye,
	EyeOff,
	Menu,
	LayoutGrid,
	PanelLeftClose,
	PanelLeft,
	Terminal,
	Bot,
	Palette,
	Moon,
	Search,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
	DropdownMenu,
	DropdownMenuTrigger,
	DropdownMenuItem,
	DropdownMenuLabel,
	DropdownMenuSeparator,
	DropdownMenuCheckboxItem,
	DropdownMenuShortcut,
} from "@/components/ui/dropdown-menu";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { useTheme } from "@/contexts/ThemeContext";
import { useAuth } from "@/contexts/AuthContext";
import { GLOBAL_TARGET } from "@/lib/authorization";
import { useAuthorization } from "@/services/authorization";
import { useEditorStore } from "@/stores/editorStore";
import { useQuickAccessStore } from "@/stores/quickAccessStore";
import { NotificationCenter } from "@/components/layout/NotificationCenter";
import { PasskeySetupBadge } from "@/components/PasskeySetupBadge";
import { HeaderStatusIndicators } from "./HeaderStatusIndicators";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { useProfile } from "@/hooks/useProfile";
import { profileService } from "@/services/profile";
import {
	BifrostRunMenu,
	useBifrostRunInfo,
} from "@/components/layout/BifrostRunMenu";
import { HelpMenu } from "./HelpMenu";
import { lazyWithReload } from "@/lib/lazy-with-reload";

const ProductUpdatesDialog = lazyWithReload(() =>
	import("./ProductUpdatesDialog").then((module) => ({
		default: module.ProductUpdatesDialog,
	})),
);

interface HeaderProps {
	onMobileMenuToggle?: () => void;
	onSidebarToggle?: () => void;
	isSidebarCollapsed?: boolean;
	/** A route-owned leading control group for a compact, attached toolbar. */
	leading?: ReactNode;
	compact?: boolean;
}

export function Header({
	onMobileMenuToggle,
	onSidebarToggle,
	isSidebarCollapsed = false,
	leading,
	compact = false,
}: HeaderProps = {}) {
	const accountTrigger = useRef<HTMLButtonElement>(null);
	const navigate = useNavigate();
	const { theme, toggleTheme } = useTheme();
	const { data: runInfo } = useBifrostRunInfo();
	const [assistantOpen, setAssistantOpen] = useState(false);
	const presentationMode = usePresentationStore((state) => state.enabled);
	const togglePresentation = usePresentationStore((state) => state.toggle);
	const compactHeader = useMediaQuery("(max-width: 1279px)");
	const mobileHeader = useMediaQuery("(max-width: 639px)");
	const { user, logout } = useAuth();
	const { canAt } = useAuthorization();
	const canReadSettings = canAt("settings.read", GLOBAL_TARGET);
	const canWriteSettings = canAt("settings.readwrite", GLOBAL_TARGET);
	const canWriteRepository = canAt("repository.readwrite", GLOBAL_TARGET);
	const openEditor = useEditorStore((state) => state.openEditor);
	const openQuickAccess = useQuickAccessStore(
		(state) => state.openQuickAccess,
	);

	// Profile data via React Query (cached)
	// dataUpdatedAt provides a stable timestamp for cache-busting avatar URLs
	const { data: profile, dataUpdatedAt } = useProfile();
	const userEmail = profile?.email || user?.email || "Loading...";
	const userName = profile
		? profile.name || profile.email.split("@")[0]
		: user?.name || user?.email?.split("@")[0] || "User";

	// Compute avatar URL with cache-busting timestamp from React Query
	// Using dataUpdatedAt avoids calling Date.now() during render
	const avatarUrl =
		profile?.has_avatar && dataUpdatedAt
			? `${profileService.getAvatarUrl()}?t=${dataUpdatedAt}`
			: null;

	// Get initials for avatar fallback
	const getInitials = () => {
		if (profile?.name) {
			return profile.name
				.split(" ")
				.map((n) => n[0])
				.join("")
				.toUpperCase()
				.slice(0, 2);
		}
		if (profile?.email || userEmail) {
			return (profile?.email || userEmail)[0].toUpperCase();
		}
		return "U";
	};

	return (
		<header
						className={
				compact
					? "relative z-10 flex min-h-11 shrink-0 border-b bg-background/95 backdrop-blur supports-[backdrop-filter]:bg-background/60"
					: "sticky top-0 z-40 min-h-16 w-full border-b bg-background/95 backdrop-blur supports-[backdrop-filter]:bg-background/60"
			}
		>
			<div
				className={
					compact
						? "flex min-h-11 w-full items-center gap-0 px-0 sm:px-2"
						: "flex min-h-[calc(4rem-1px)] items-center px-1 py-2 sm:py-0 sm:px-4 lg:px-6"
				}
			>
				{/* Mobile Menu Button */}
				<Button
					variant="ghost"
					size="icon-lg"
					aria-label="Open navigation"
					title="Open Bifrost Navigation"
					data-mobile-navigation-trigger
					className={compact ? "size-11 shrink-0 md:hidden" : "md:hidden sm:mr-2"}
					onClick={onMobileMenuToggle}
				>
					{compact ? <LayoutGrid className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
				</Button>

				{/* Desktop Sidebar Toggle */}
				{!compact && (
					<Button
						variant="ghost"
						size="icon-lg"
						className="hidden md:flex mr-2"
						onClick={onSidebarToggle}
						title={
							isSidebarCollapsed
								? "Expand sidebar"
								: "Collapse sidebar"
						}
					>
						{isSidebarCollapsed ? (
							<PanelLeft className="h-5 w-5" />
						) : (
							<PanelLeftClose className="h-5 w-5" />
						)}
					</Button>
				)}

				{leading && (
					<div

						className={
							compact
								? "flex min-w-0 flex-1 items-center gap-0"
								: "flex min-w-0 flex-1 items-center gap-1"
						}
					>
						{leading}
					</div>
				)}
				{/* Spacer */}
				{!compact && <div className="hidden flex-1 sm:block" />}

				<div className={compact ? "flex shrink-0 items-center justify-end" : "flex min-w-0 flex-1 flex-nowrap items-center justify-end sm:flex-none"}>
					{!compact && !compactHeader && <HeaderStatusIndicators />}

					{/* Search Button */}
					<Button
						variant="ghost"
						size="icon-lg"
						className={compact ? "size-11 shrink-0 max-[479px]:hidden" : "sm:mr-2 lg:mr-4"}
						onClick={() => openQuickAccess()}
						title="Search (Cmd+K)"
					>
						<Search className="h-4 w-4" />
					</Button>

					{/* Notification Center */}
					<div className={compact ? "shrink-0" : "sm:mr-2"}>
						<NotificationCenter triggerClassName="size-11" />
					</div>
				</div>

				{/* User Menu */}
				<DropdownMenu>
					<DropdownMenuTrigger asChild>
						<Button
							variant="ghost"
					className={
						compact
							? "size-11 shrink-0 px-2"
							: "min-h-11 min-w-11 shrink-0 gap-2 px-2 sm:px-4"
					}
							aria-label="Account menu"
							ref={accountTrigger}
							data-editor-launcher={
								canWriteRepository ? "" : undefined
							}
						>
							<Avatar
								data-pii
								data-pii-avatar
								className="h-6 w-6"
							>
								<AvatarImage src={avatarUrl || undefined} />
								<AvatarFallback className="text-xs">
									{getInitials()}
								</AvatarFallback>
							</Avatar>
						<span
								data-pii
							className={
								compact
									? "sr-only"
									: "hidden max-w-48 truncate xl:inline-block"
							}
							>
								{userName}
							</span>
						<ChevronDown
							className={compact ? "sr-only" : "hidden h-4 w-4 sm:block"}
						/>
						</Button>
					</DropdownMenuTrigger>
					<AccountMenuContent
						name={userName}
						email={userEmail}
						initials={getInitials()}
						avatarUrl={avatarUrl}
						onSettings={() => navigate("/user-settings")}
						onLogout={logout}
						showVersion
					>
						{compact && (
							<DropdownMenuItem className="min-h-11 min-[480px]:hidden" onSelect={() => openQuickAccess()}>
								<Search className="size-4" /> Search Bifrost
							</DropdownMenuItem>
						)}
						<PasskeySetupBadge />
						<DropdownMenuSeparator />
						<AccountMenuSub
							label="Appearance"
							icon={<Palette className="size-4" />}
						>
							<DropdownMenuCheckboxItem
								className="min-h-11"
								checked={theme === "dark"}
								onCheckedChange={toggleTheme}
							>
								<Moon className="size-4" />
								Dark Theme
							</DropdownMenuCheckboxItem>
							<DropdownMenuCheckboxItem
								className="min-h-11"
								checked={presentationMode}
								onCheckedChange={togglePresentation}
								title="Visual masking for demos, not access control"
							>
								{presentationMode ? (
									<EyeOff className="size-4" />
								) : (
									<Eye className="size-4" />
								)}
								Presentation Mode
							</DropdownMenuCheckboxItem>
						</AccountMenuSub>
						{canReadSettings && <HelpMenu />}
						{(runInfo?.enabled || canWriteRepository) && (
							<>
								<DropdownMenuSeparator />
								<DropdownMenuLabel>
									Workspace Tools
								</DropdownMenuLabel>
								{runInfo?.enabled && (
									<DropdownMenuItem
										className="min-h-11"
										onSelect={() => setAssistantOpen(true)}
									>
										<Bot className="size-4" />
										Connect AI Assistants
									</DropdownMenuItem>
								)}
								{canWriteRepository && (
									<DropdownMenuItem
										className="min-h-11"
										onSelect={() => openEditor()}
									>
										<Terminal className="size-4" />
										Open Editor / Shell
										<DropdownMenuShortcut>
											⌘/
										</DropdownMenuShortcut>
									</DropdownMenuItem>
								)}
							</>
						)}
					</AccountMenuContent>
				</DropdownMenu>
			</div>
			{!compact && compactHeader && !mobileHeader && (
				<div
					className="flex flex-wrap items-center justify-end gap-1 px-3 pb-2 empty:hidden sm:px-4"
					aria-label="Workspace status"
				>
					<HeaderStatusIndicators />
				</div>
			)}
			<BifrostRunMenu
				returnFocusRef={accountTrigger}
				open={assistantOpen}
				onOpenChange={setAssistantOpen}
			/>
			{canWriteSettings && user?.id && (
				<Suspense fallback={null}>
					<ProductUpdatesDialog key={user.id} adminId={user.id} />
				</Suspense>
			)}
		</header>
	);
}
