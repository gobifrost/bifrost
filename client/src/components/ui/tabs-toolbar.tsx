import type * as React from "react";
import { TabsList } from "./tabs";

/** Keep actions out of the tablist so arrow keys only visit tabs. */
export function TabsToolbar({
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
