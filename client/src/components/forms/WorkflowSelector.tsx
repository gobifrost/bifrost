import { useMemo, useState } from "react";
import { ChevronsUpDown, Loader2 } from "lucide-react";
import {
	Command,
	CommandEmpty,
	CommandGroup,
	CommandInput,
	CommandItem,
	CommandList,
} from "@/components/ui/command";
import {
	Popover,
	PopoverContent,
	PopoverTrigger,
} from "@/components/ui/popover";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { $api } from "@/lib/api-client";
import type { components } from "@/lib/v1";

type WorkflowMetadata = components["schemas"]["WorkflowMetadata"];

interface WorkflowSelectorProps {
	/** Currently selected workflow ID */
	value: string | undefined;
	/** Callback when workflow is selected */
	onChange: (workflowId: string | undefined) => void;
	/** Placeholder text */
	placeholder?: string;
	/** Additional CSS classes */
	className?: string;
}

/** Searchable, clearable picker over the workflows the caller can see. */
export function WorkflowSelector({
	value,
	onChange,
	placeholder = "Select a workflow",
	className,
}: WorkflowSelectorProps) {
	const {
		data: workflows,
		isLoading,
		error,
		refetch,
		isFetching,
	} = $api.useQuery("get", "/api/workflows", {
		params: { query: {} },
	});

	// Sort workflows: global first (no org), then alphabetically by name
	const sortedWorkflows = useMemo(() => {
		return [...(workflows ?? [])].sort((a, b) => {
			// Global workflows (no org_id) come first
			const aIsGlobal = !a.organization_id;
			const bIsGlobal = !b.organization_id;
			if (aIsGlobal !== bIsGlobal) {
				return aIsGlobal ? -1 : 1;
			}
			// Then sort alphabetically by name
			return (a.name ?? "").localeCompare(b.name ?? "");
		});
	}, [workflows]);

	// Find the selected workflow for display
	const selectedWorkflow = useMemo(() => {
		if (!value) return null;
		return (
			sortedWorkflows.find((w) => w.id === value || w.name === value) ??
			null
		);
	}, [value, sortedWorkflows]);

	if (isLoading) {
		return (
			<div
				className={cn(
					"flex min-h-11 min-w-0 items-center gap-2 px-3 py-2 rounded-[var(--bf-radius-control)] border bg-muted/30",
					className,
				)}
			>
				<Loader2 className="h-4 w-4 motion-safe:animate-spin text-muted-foreground" />
				<span className="text-sm text-muted-foreground">
					Loading workflows...
				</span>
			</div>
		);
	}

	if (error && !workflows) {
		return (
			<div
				className={cn(
					"min-w-0 space-y-3 rounded-[var(--bf-radius-control)] border p-3",
					className,
				)}
			>
				<span role="alert" className="block text-sm text-destructive">
					Failed to load workflows
				</span>
				<Button
					type="button"
					variant="outline"
					className="min-h-11"
					disabled={isFetching}
					onClick={() => void refetch()}
				>
					Retry workflows
				</Button>
			</div>
		);
	}

	const readWarning = error ? (
		<div
			role="alert"
			className="mb-2 min-w-0 space-y-2 text-sm text-destructive"
		>
			Could not refresh workflows. Showing the last loaded list.
			<Button
				type="button"
				variant="outline"
				className="min-h-11"
				disabled={isFetching}
				onClick={() => void refetch()}
			>
				Retry workflows
			</Button>
		</div>
	) : null;

	return (
		<>
			{readWarning}
			<ComboboxWorkflowSelector
				value={value}
				onChange={onChange}
				placeholder={placeholder}
				className={className}
				workflows={sortedWorkflows}
				selectedWorkflow={selectedWorkflow}
			/>
		</>
	);
}

function ComboboxWorkflowSelector({
	value,
	onChange,
	placeholder,
	className,
	workflows,
	selectedWorkflow,
}: {
	value: string | undefined;
	onChange: (value: string | undefined) => void;
	placeholder: string;
	className?: string;
	workflows: WorkflowMetadata[];
	selectedWorkflow: WorkflowMetadata | null;
}) {
	const [open, setOpen] = useState(false);

	return (
		<Popover open={open} onOpenChange={setOpen}>
			<PopoverTrigger asChild>
				<Button
					type="button"
					variant="outline"
					role="combobox"
					aria-label={placeholder}
					aria-expanded={open}
					className={cn(
						"h-11 w-full min-w-0 justify-between overflow-hidden text-left font-normal",
						!value && "text-muted-foreground",
						className,
					)}
				>
					{selectedWorkflow ? (
						<div className="flex min-w-0 flex-1 items-center gap-2 overflow-hidden">
							<span className="min-w-0 truncate">
								{selectedWorkflow.name}
							</span>
						</div>
					) : (
						value || placeholder
					)}
					<div className="flex items-center gap-1 ml-2 shrink-0">
						<ChevronsUpDown className="h-4 w-4 opacity-50" />
					</div>
				</Button>
			</PopoverTrigger>
			<PopoverContent variant="picker" className="p-0" align="start">
				<Command>
					<CommandInput
						placeholder="Search workflows..."
						aria-label="Search workflows"
					/>
					<CommandList>
						<CommandEmpty>No workflows found.</CommandEmpty>
						<CommandGroup>
							{value && (
								<CommandItem
									value="__clear__"
									className="min-h-11 lg:min-h-11"
									onSelect={() => {
										onChange(undefined);
										setOpen(false);
									}}
								>
									Clear selection
								</CommandItem>
							)}
							{workflows.map((workflow) => (
								<CommandItem
									key={workflow.id}
									value={workflow.id}
									keywords={[
										workflow.name ?? "",
										workflow.description ?? "",
									]}
									className="min-h-11 lg:min-h-11"
									data-checked={value === workflow.id}
									onSelect={() => {
										onChange(workflow.id);
										setOpen(false);
									}}
								>
									<div className="min-w-0 flex flex-1 flex-col gap-1 [overflow-wrap:anywhere]">
										<div className="flex min-w-0 flex-wrap items-center gap-2">
											<span>{workflow.name}</span>
										</div>
										{workflow.description && (
											<span className="text-sm leading-6 text-muted-foreground">
												{workflow.description}
											</span>
										)}
									</div>
								</CommandItem>
							))}
						</CommandGroup>
					</CommandList>
				</Command>
			</PopoverContent>
		</Popover>
	);
}
