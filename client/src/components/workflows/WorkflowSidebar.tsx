/**
 * Workflow Sidebar Component
 *
 * Collapsible sidebar for filtering workflows by category and entity usage.
 * Shows categories and entities (forms, apps, agents) with workflow counts.
 */

import { useState } from "react";
import {
	ChevronDown,
	ChevronRight,
	FileText,
	AppWindow,
	Bot,
	X,
	Tag,
	PanelLeftClose,
	Globe,
	Unlink,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";
import { term, useTerminology } from "@/lib/terminology";
import { $api } from "@/lib/api-client";
import type { components } from "@/lib/v1";

type EntityUsage = components["schemas"]["EntityUsage"];

/** Category with workflow count */
export interface CategoryCount {
	name: string;
	count: number;
}

interface EntitySectionProps {
	title: string;
	icon: React.ReactNode;
	entities: EntityUsage[];
	selectedId: string | null;
	onSelect: (id: string | null) => void;
	isLoading: boolean;
	hasLoadError?: boolean;
}

function EntitySection({
	title,
	icon,
	entities,
	selectedId,
	onSelect,
	isLoading,
	hasLoadError = false,
}: EntitySectionProps) {
	const [isExpanded, setIsExpanded] = useState(true);

	return (
		<div className="border-b last:border-b-0">
			<button
				onClick={() => setIsExpanded(!isExpanded)}
				aria-expanded={isExpanded}
				className="flex items-center justify-between w-full py-3 pl-3 pr-6 hover:bg-muted/50 transition-colors text-left"
			>
				<div className="flex items-center gap-2">
					{isExpanded ? (
						<ChevronDown className="h-4 w-4 text-muted-foreground" />
					) : (
						<ChevronRight className="h-4 w-4 text-muted-foreground" />
					)}
					{icon}
					<span className="font-medium text-sm">{title}</span>
				</div>
				<Badge variant="secondary" className="text-xs">
					{isLoading ? "..." : hasLoadError && entities.length === 0 ? "—" : entities.length}
				</Badge>
			</button>

			{isExpanded && (
				<div className="pb-2">
					{isLoading ? (
						<div className="px-3 space-y-2">
							{[...Array(3)].map((_, i) => (
								<Skeleton key={i} className="h-8 w-full" />
							))}
						</div>
					) : hasLoadError && entities.length === 0 ? null : entities.length === 0 ? (
						<div className="px-6 py-2 text-xs text-muted-foreground italic">
							No {title.toLowerCase()} found
						</div>
					) : (
						<div className="space-y-0.5 px-2">
							{entities.map((entity) => (
								<button
									key={entity.id}
 aria-pressed={selectedId === entity.id}
									onClick={() =>
										onSelect(
											selectedId === entity.id
												? null
												: entity.id,
										)
									}
									className={cn(
										"flex min-h-11 w-full items-center rounded-[var(--bf-radius-control)] px-4 py-2 text-sm transition-colors",
										selectedId === entity.id
											? "bg-primary/10 text-primary font-medium"
											: "hover:bg-muted/50 text-foreground",
									)}
								>
									<span className="flex-1 text-left min-w-0 whitespace-normal [overflow-wrap:anywhere]">
										{entity.name}
									</span>
									<Badge
										variant={
											entity.workflow_count === 0
												? "outline"
												: "secondary"
										}
										className={cn(
											"text-xs ml-auto shrink-0",
											entity.workflow_count === 0 &&
												"text-muted-foreground",
										)}
									>
										{entity.workflow_count}
									</Badge>
								</button>
							))}
						</div>
					)}
				</div>
			)}
		</div>
	);
}

export interface WorkflowSidebarProps {
	/** Categories with workflow counts */
	categories: CategoryCount[];
	/** Whether categories are loading */
	categoriesLoading?: boolean;
	/** Selected category filter */
	selectedCategory: string | null;
	/** Callback when category filter changes */
	onCategorySelect: (category: string | null) => void;
	/** Selected form ID filter */
	selectedFormId: string | null;
	/** Selected app ID filter */
	selectedAppId: string | null;
	/** Selected agent ID filter */
	selectedAgentId: string | null;
	/** Callback when form filter changes */
	onFormSelect: (formId: string | null) => void;
	/** Callback when app filter changes */
	onAppSelect: (appId: string | null) => void;
	/** Callback when agent filter changes */
	onAgentSelect: (agentId: string | null) => void;
	/** Whether endpoint filter is active */
	endpointFilter: boolean;
	/** Callback when endpoint filter changes */
	onEndpointFilterChange: (enabled: boolean) => void;
	/** Whether orphaned-only filter is active */
	orphanedFilter: boolean;
	/** Callback when orphaned filter changes */
	onOrphanedFilterChange: (enabled: boolean) => void;
	/** Organization scope for filtering */
	scope?: string;
	/** Callback to close/collapse the sidebar */
	onClose?: () => void;
	/** Additional CSS classes */
	className?: string;
}

/**
 * Workflow Sidebar
 *
 * Shows categories and entities (forms, apps, agents) with workflow counts.
 * Click a category or entity to filter the workflow list.
 */
export function WorkflowSidebar({
	categories,
	categoriesLoading = false,
	selectedCategory,
	onCategorySelect,
	selectedFormId,
	selectedAppId,
	selectedAgentId,
	onFormSelect,
	onAppSelect,
	onAgentSelect,
	endpointFilter,
	onEndpointFilterChange,
	orphanedFilter,
	onOrphanedFilterChange,
	scope,
	onClose,
	className,
}: WorkflowSidebarProps) {
	const terminology = useTerminology();
	const { data, isLoading, isError, isFetching, refetch } = $api.useQuery(
		"get",
		"/api/workflows/usage-stats",
		{
			params: {
				query: {
					scope,
				},
			},
		},
	);

	const hasActiveFilter =
		selectedCategory !== null ||
		selectedFormId !== null ||
		selectedAppId !== null ||
		selectedAgentId !== null ||
		endpointFilter ||
		orphanedFilter;

	const clearFilters = () => {
		onCategorySelect(null);
		onFormSelect(null);
		onAppSelect(null);
		onAgentSelect(null);
		onEndpointFilterChange(false);
		onOrphanedFilterChange(false);
	};

	// Find selected filter name for display
	const getSelectedFilterName = (): string | null => {
		if (orphanedFilter) {
			return "Orphaned";
		}
		if (endpointFilter) {
			return "Endpoint Enabled";
		}
		if (selectedCategory) {
			return selectedCategory;
		}
		if (selectedFormId && data?.forms) {
			return (
				data.forms.find((f) => f.id === selectedFormId)?.name ?? null
			);
		}
		if (selectedAppId && data?.apps) {
			return data.apps.find((a) => a.id === selectedAppId)?.name ?? null;
		}
		if (selectedAgentId && data?.agents) {
			return (
				data.agents.find((a) => a.id === selectedAgentId)?.name ?? null
			);
		}
		return null;
	};

	const selectedFilterName = getSelectedFilterName();

	return (
		<div
			className={cn(
				"flex h-full flex-col overflow-hidden rounded-[var(--bf-radius-surface)] bg-card shadow-sm ring-1 ring-foreground/5 dark:ring-foreground/10",
				className,
			)}
		>
			{/* Header */}
			<div className="flex items-center justify-between border-b px-4 py-3">
				<span className="font-medium text-sm">Filters</span>
				<div className="flex items-center gap-1">
					{hasActiveFilter && (
						<Button
							variant="ghost"
							size="sm"
 className="min-h-11"
							onClick={clearFilters}
						>
							<X />
							Clear
						</Button>
					)}
					{onClose && (
						<Button
							variant="ghost"
							size="icon-lg"
							onClick={onClose}
							title="Hide filters"
							aria-label="Hide filters"
						>
							<PanelLeftClose className="size-4" />
						</Button>
					)}
				</div>
			</div>

			{/* Active Filter Display */}
			{hasActiveFilter && selectedFilterName && (
				<div className="px-3 py-2 bg-primary/5 border-b">
					<div className="text-xs text-muted-foreground">
						Filtering by:
					</div>
					<div className="text-sm font-medium text-primary [overflow-wrap:anywhere]">
						{selectedFilterName}
					</div>
				</div>
			)}

			{/* Filter Sections */}
			<div className="flex-1 overflow-auto">
				{/* By Category */}
				<div className="px-3 pt-3 pb-1">
					<span className="text-xs font-medium text-muted-foreground uppercase tracking-wider">
						By Category
					</span>
				</div>
				<EntitySection
					title="Categories"
					icon={<Tag className="h-4 w-4 text-muted-foreground" />}
					entities={categories.map(({ name, count }) => ({
						id: name,
						name,
						workflow_count: count,
					}))}
					selectedId={selectedCategory}
					onSelect={onCategorySelect}
					isLoading={categoriesLoading}
				/>

				{/* By Status */}
				<div className="px-3 pt-3 pb-1">
					<span className="text-xs font-medium text-muted-foreground uppercase tracking-wider">
						By Status
					</span>
				</div>
				<div className="border-b space-y-0.5 px-2 pb-2">
					<button
						aria-pressed={endpointFilter}
 onClick={() => onEndpointFilterChange(!endpointFilter)}
						className={cn(
							"flex min-h-11 items-center w-full rounded-[var(--bf-radius-control)] px-4 py-2 text-sm transition-colors",
							endpointFilter
								? "bg-primary/10 text-primary font-medium"
								: "hover:bg-muted/50 text-foreground",
						)}
					>
						<Globe className="h-4 w-4 mr-2 text-muted-foreground" />
						<span className="flex-1 text-left min-w-0 whitespace-normal [overflow-wrap:anywhere]">
							Endpoint Enabled
						</span>
					</button>
					<button
						aria-pressed={orphanedFilter}
 onClick={() => onOrphanedFilterChange(!orphanedFilter)}
						className={cn(
							"flex min-h-11 items-center w-full rounded-[var(--bf-radius-control)] px-4 py-2 text-sm transition-colors",
							orphanedFilter
								? "bg-primary/10 text-primary font-medium"
								: "hover:bg-muted/50 text-foreground",
						)}
					>
						<Unlink className="h-4 w-4 mr-2 text-muted-foreground" />
						<span className="flex-1 text-left min-w-0 whitespace-normal [overflow-wrap:anywhere]">
							Orphaned
						</span>
					</button>
				</div>

				{/* By Usage */}
				<div className="px-3 pt-3 pb-1">
					<span className="text-xs font-medium text-muted-foreground uppercase tracking-wider">
						By Usage
					</span>
				</div>
				{isError && <div role="alert" className="mx-3 mb-3 space-y-2 rounded-[var(--bf-radius-surface)] border border-destructive/30 p-3 text-sm"><p>Could not load workflow usage filters.</p><Button variant="outline" className="min-h-11" disabled={isFetching} onClick={() => void refetch()}>Retry usage filters</Button></div>}
				<EntitySection
					title={term(terminology, "form", "plural")}
					icon={
						<FileText className="h-4 w-4 text-muted-foreground" />
					}
					entities={data?.forms ?? []}
					selectedId={selectedFormId}
					onSelect={(id) => {
						onFormSelect(id);
						if (id) {
							onAppSelect(null);
							onAgentSelect(null);
						}
					}}
					isLoading={isLoading}
 hasLoadError={isError}
				/>
				<EntitySection
					title={term(terminology, "app", "plural")}
					icon={
						<AppWindow className="h-4 w-4 text-muted-foreground" />
					}
					entities={data?.apps ?? []}
					selectedId={selectedAppId}
					onSelect={(id) => {
						onAppSelect(id);
						if (id) {
							onFormSelect(null);
							onAgentSelect(null);
						}
					}}
					isLoading={isLoading}
 hasLoadError={isError}
				/>
				<EntitySection
					title={term(terminology, "agent", "plural")}
					icon={<Bot className="h-4 w-4 text-muted-foreground" />}
					entities={data?.agents ?? []}
					selectedId={selectedAgentId}
					onSelect={(id) => {
						onAgentSelect(id);
						if (id) {
							onFormSelect(null);
							onAppSelect(null);
						}
					}}
					isLoading={isLoading}
 hasLoadError={isError}
				/>
			</div>
		</div>
	);
}
