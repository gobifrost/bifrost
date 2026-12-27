// Right-click and button menus share the same geometry. Radix supplies
// different positioning variables for each type of popover.
export const menuSurface =
	"z-50 min-w-36 overflow-x-hidden overflow-y-auto rounded-[var(--bf-radius-feature)] border border-border bg-popover p-1 text-popover-foreground shadow-lg [overflow-wrap:anywhere] [animation-duration:var(--bf-motion-disclosure)] motion-reduce:animate-none! motion-reduce:transition-none data-[side=bottom]:slide-in-from-top-1 data-[side=left]:slide-in-from-right-1 data-[side=right]:slide-in-from-left-1 data-[side=top]:slide-in-from-bottom-1 data-open:animate-in data-open:fade-in-0 data-closed:animate-out data-closed:fade-out-0";

const row =
	"relative flex min-h-8 max-sm:min-h-11 pointer-coarse:min-h-11 cursor-default items-center gap-2.5 rounded-[var(--bf-radius-control)] px-2 py-1.5 text-sm outline-hidden select-none focus:bg-accent focus:text-accent-foreground data-inset:pl-8 data-disabled:pointer-events-none data-disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4";

export const menuItem = [
	row,
	"data-[variant=destructive]:text-destructive data-[variant=destructive]:focus:bg-destructive/10 data-[variant=destructive]:focus:text-destructive dark:data-[variant=destructive]:focus:bg-destructive/20",
];

export const menuChoice = [row, "pr-8"];
export const menuSubTrigger = [
	row,
	"data-open:bg-accent data-open:text-accent-foreground",
];
export const menuLabel =
	"px-2 py-1 text-xs font-medium text-muted-foreground data-inset:pl-8";
export const menuSeparator = "mx-1 my-1 h-px bg-border/70";
export const menuShortcut =
	"ml-auto pl-3 text-xs tabular-nums text-muted-foreground";
