/**
 * App Code Runtime
 *
 * Holds the `$` registry: every platform name a v1 app can import from
 * "bifrost". `initReactShim()` publishes it as `globalThis.__bifrost_platform`,
 * and the `bifrost` package that the server-side bundler generates for each app
 * reads the names the app imports from there.
 */

import React from "react";
import * as LucideIcons from "lucide-react";
import { createPlatformScope } from "./app-code-platform/scope";
import * as RouterModule from "./app-code-platform/router";

// Utilities
import * as utils from "./utils";
import { clsx } from "clsx";

// UI Components - import entire modules
import * as ButtonModule from "@/components/ui/button";
import * as InputModule from "@/components/ui/input";
import * as LabelModule from "@/components/ui/label";
import * as TextareaModule from "@/components/ui/textarea";
import * as CardModule from "@/components/ui/card";
import * as BadgeModule from "@/components/ui/badge";
import * as AvatarModule from "@/components/ui/avatar";
import * as CheckboxModule from "@/components/ui/checkbox";
import * as SwitchModule from "@/components/ui/switch";
import * as SelectModule from "@/components/ui/select";
import * as TableModule from "@/components/ui/table";
import * as TabsModule from "@/components/ui/tabs";
import * as DialogModule from "@/components/ui/dialog";
import * as DropdownMenuModule from "@/components/ui/dropdown-menu";
import * as TooltipModule from "@/components/ui/tooltip";
import * as ProgressModule from "@/components/ui/progress";
import * as SkeletonModule from "@/components/ui/skeleton";
import * as AlertModule from "@/components/ui/alert";
import * as AccordionModule from "@/components/ui/accordion";
import * as CollapsibleModule from "@/components/ui/collapsible";
import * as PopoverModule from "@/components/ui/popover";
import * as RadioGroupModule from "@/components/ui/radio-group";
import * as SliderModule from "@/components/ui/slider";
import * as ToggleModule from "@/components/ui/toggle";
import * as ToggleGroupModule from "@/components/ui/toggle-group";
import * as HoverCardModule from "@/components/ui/hover-card";
import * as CommandModule from "@/components/ui/command";
import * as AlertDialogModule from "@/components/ui/alert-dialog";
import * as ContextMenuModule from "@/components/ui/context-menu";
import * as SheetModule from "@/components/ui/sheet";
import * as SeparatorModule from "@/components/ui/separator";
import * as ComboboxModule from "@/components/ui/combobox";
import * as PaginationModule from "@/components/ui/pagination";
import * as TagsInputModule from "@/components/ui/tags-input";
import * as MultiComboboxModule from "@/components/ui/multi-combobox";
import { Calendar as CalendarPicker, CalendarDayButton } from "@/components/ui/calendar";
import * as DateRangePickerModule from "@/components/ui/date-range-picker";

// Utilities - date-fns
import { format } from "date-fns";

// Toast notifications via Sonner — <Toaster /> is mounted in main.tsx.
import { toast } from "sonner";

/**
 * The $ registry - contains EVERYTHING available to user code
 *
 * New names must also be added to `api/bifrost/platform_names.py`, which the
 * bundler uses to decide what to read from here.
 *
 * IMPORTANT: Platform scope is spread AFTER React Router exports, so wrapped
 * navigation components (Link, NavLink, Navigate, useNavigate) from the platform
 * take precedence over the raw React Router versions.
 */
export const $: Record<string, unknown> = {
	// React core and all hooks
	React,
	...React,

	// React Router - selective exports (excludes Link, NavLink, Navigate, useNavigate)
	...RouterModule,

	// Lucide icons - all of them
	// MUST come before platform scope so Link/NavLink/Navigate navigation components
	// override Lucide's Link icon
	...LucideIcons,

	// Re-assert global built-ins. Lucide ships icons named Map, Set, Type, Filter,
	// Form, etc. — without this, `new Map()` in user code resolves to the Map
	// *icon* component and crashes with "Map2 is not a constructor".
	Map: globalThis.Map,
	Set: globalThis.Set,
	WeakMap: globalThis.WeakMap,
	WeakSet: globalThis.WeakSet,
	Date: globalThis.Date,

	// Platform APIs (useWorkflowQuery, useWorkflowMutation, navigate, useUser, etc.)
	// MUST come after Lucide icons to override Link, NavLink, Navigate, useNavigate
	...createPlatformScope(),

	// Utilities
	...utils,
	clsx,

	// UI Components - spread all exports from each module
	...ButtonModule,
	...InputModule,
	...LabelModule,
	...TextareaModule,
	...CardModule,
	...BadgeModule,
	...AvatarModule,
	...CheckboxModule,
	...SwitchModule,
	...SelectModule,
	...TableModule,
	...TabsModule,
	...DialogModule,
	...DropdownMenuModule,
	...TooltipModule,
	...ProgressModule,
	...SkeletonModule,
	...AlertModule,
	...AccordionModule,
	...CollapsibleModule,
	...PopoverModule,
	...RadioGroupModule,
	...SliderModule,
	...ToggleModule,
	...ToggleGroupModule,
	...HoverCardModule,
	...CommandModule,
	...AlertDialogModule,
	...ContextMenuModule,
	...SheetModule,
	...SeparatorModule,
	...ComboboxModule,
	...PaginationModule,
	...TagsInputModule,
	...MultiComboboxModule,
	CalendarPicker,
	CalendarDayButton,
	...DateRangePickerModule,

	// Utilities - date-fns
	format,

	// Toast notifications (Sonner)
	toast,
};
