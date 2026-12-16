import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { Tabs as TabsPrimitive } from "radix-ui";

import { cn } from "@/lib/utils";

function Tabs({
	className,
	orientation = "horizontal",
	...props
}: React.ComponentProps<typeof TabsPrimitive.Root>) {
	return (
		<TabsPrimitive.Root
			data-slot="tabs"
			orientation={orientation}
			data-orientation={orientation}
			className={cn(
				"group/tabs flex gap-2 data-horizontal:flex-col",
				className,
			)}
			{...props}
		/>
	);
}

const tabsListVariants = cva(
	"group/tabs-list inline-flex w-fit items-center justify-center text-muted-foreground group-data-horizontal/tabs:h-9 group-data-horizontal/tabs:overflow-y-hidden group-data-horizontal/tabs:data-[variant=line]:h-auto group-data-horizontal/tabs:data-[variant=line]:min-h-10 group-data-horizontal/tabs:[&.flex-wrap]:h-auto [&.flex-wrap]:gap-1 [&.flex-wrap>[data-slot=tabs-trigger]]:min-h-11 group-data-vertical/tabs:h-fit group-data-vertical/tabs:flex-col data-[variant=line]:rounded-none data-[variant=line]:border-0 group-data-horizontal/tabs:data-[variant=line]:border-b data-[variant=line]:bg-transparent data-[variant=line]:p-0",
	{
		variants: {
			variant: {
				default:
					"gap-0.5 rounded-[var(--bf-radius-feature)] bg-muted/80 p-[3px] ring-1 ring-inset ring-border/60 dark:bg-background/60",
				line: "gap-1",
			},
		},
		defaultVariants: {
			variant: "default",
		},
	},
);

function TabsList({
	className,
	variant = "default",
	...props
}: React.ComponentProps<typeof TabsPrimitive.List> &
	VariantProps<typeof tabsListVariants>) {
	return (
		<TabsPrimitive.List
			data-slot="tabs-list"
			data-variant={variant}
			className={cn(tabsListVariants({ variant }), className)}
			{...props}
		/>
	);
}

/** Keep actions out of the tablist so arrow keys only visit tabs. */
function TabsToolbar({
	actions,
	children,
	...props
}: Omit<React.ComponentProps<typeof TabsList>, "variant" | "className"> & {
	actions?: React.ReactNode;
}) {
	return (
		<div className="@container">
			<div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3 @min-[36rem]:border-b">
				<TabsList
					variant="line"
					className="w-full justify-start @min-[36rem]:w-auto @min-[36rem]:gap-4 @min-[36rem]:border-b-0! [&>button]:min-h-11 [&>button]:px-1 [&>button]:text-xs @min-[22rem]:[&>button]:text-sm @min-[36rem]:[&>button]:flex-none"
					{...props}
				>
					{children}
				</TabsList>
				{actions && (
					<div className="ml-auto flex items-center gap-2 @min-[36rem]:pb-1">
						{actions}
					</div>
				)}
			</div>
		</div>
	);
}

function TabsTrigger({
	className,
	...props
}: React.ComponentProps<typeof TabsPrimitive.Trigger>) {
	return (
		<TabsPrimitive.Trigger
			data-slot="tabs-trigger"
			className={cn(
				"relative inline-flex h-full flex-1 items-center justify-center gap-1.5 rounded-[var(--bf-radius-control)] border border-transparent px-2 py-1 text-sm font-medium whitespace-nowrap text-muted-foreground transition-[color,background-color,border-color,box-shadow,transform] duration-[var(--bf-motion-feedback)] hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 dark:text-muted-foreground dark:hover:text-foreground group-data-vertical/tabs:w-full group-data-vertical/tabs:justify-start group-data-vertical/tabs:px-3 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
				"group-data-[variant=line]/tabs-list:h-auto group-data-[variant=line]/tabs-list:self-stretch",
				"group-data-[variant=default]/tabs-list:data-[state=inactive]:hover:bg-card/60 group-data-[variant=default]/tabs-list:data-active:border-border/70 group-data-[variant=default]/tabs-list:data-active:bg-card group-data-[variant=default]/tabs-list:data-active:text-foreground group-data-[variant=default]/tabs-list:data-active:shadow-sm dark:group-data-[variant=default]/tabs-list:data-active:bg-secondary",
				"group-data-[variant=line]/tabs-list:data-active:text-primary",
				"after:absolute after:bg-primary after:opacity-0 after:transition-opacity after:duration-[var(--bf-motion-feedback)] group-data-horizontal/tabs:after:inset-x-0 group-data-horizontal/tabs:after:bottom-0 group-data-horizontal/tabs:after:h-0.5 group-data-vertical/tabs:after:inset-y-0 group-data-vertical/tabs:after:-right-1 group-data-vertical/tabs:after:w-0.5 group-data-[variant=line]/tabs-list:data-active:after:opacity-100 motion-reduce:transition-none motion-reduce:after:transition-none",
				className,
			)}
			{...props}
		/>
	);
}

function TabsContent({
	className,
	...props
}: React.ComponentProps<typeof TabsPrimitive.Content>) {
	return (
		<TabsPrimitive.Content
			data-slot="tabs-content"
			className={cn("flex-1 text-sm outline-none", className)}
			{...props}
		/>
	);
}

export {
	Tabs,
	TabsList,
	TabsToolbar,
	TabsTrigger,
	TabsContent,
	tabsListVariants,
};
