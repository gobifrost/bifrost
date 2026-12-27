import { useState, useId } from "react";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogFooter,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { AlertCircle, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { useCreateSubscription } from "@/services/events";
import { useWorkflows } from "@/hooks/useWorkflows";
import { useAgents } from "@/hooks/useAgents";
import { WorkflowSelectorDialog } from "@/components/workflows/WorkflowSelectorDialog";
import { AgentSelectorDialog } from "@/components/agents/AgentSelectorDialog";
import { InputMappingForm } from "@/components/events/InputMappingForm";
import { cleanInputMapping } from "./input-mapping";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import type { components } from "@/lib/v1";

type WorkflowMetadata = components["schemas"]["WorkflowMetadata"];

interface CreateSubscriptionDialogProps {
	open: boolean;
	onOpenChange: (open: boolean) => void;
	sourceId: string;
	onSuccess?: () => void;
}

function CreateSubscriptionDialogContent({
	onOpenChange,
	sourceId,
	onSuccess,
	createMutation,
}: Omit<CreateSubscriptionDialogProps, "open"> & {
	createMutation: ReturnType<typeof useCreateSubscription>;
}) {
	const formId = useId();

	// Form state
	const [targetType, setTargetType] = useState<"workflow" | "agent">(
		"workflow",
	);
	const [workflowId, setWorkflowId] = useState("");
	const [agentId, setAgentId] = useState("");
	const [eventType, setEventType] = useState("");
	const [inputMapping, setInputMapping] = useState<Record<string, unknown>>(
		{},
	);
	const [errors, setErrors] = useState<string[]>([]);
	const [workflowDialogOpen, setWorkflowDialogOpen] = useState(false);
	const [agentDialogOpen, setAgentDialogOpen] = useState(false);

	// Fetch available workflows for display name lookup
	const { data: workflowsData } = useWorkflows();
	const workflows: WorkflowMetadata[] = workflowsData || [];

	// Fetch available agents
	const { data: agentsData } = useAgents();
	const agents = agentsData || [];

	// Get selected workflow for display and parameter info
	const selectedWorkflow = workflows.find((w) => w.id === workflowId);

	const isLoading = createMutation.isPending;

	const handleWorkflowSelect = (ids: string[]) => {
		const newId = ids[0] || "";
		setWorkflowId(newId);
		// Reset input mapping when workflow changes
		setInputMapping({});
	};

	const validateForm = (): boolean => {
		const newErrors: string[] = [];
		if (targetType === "workflow" && !workflowId) {
			newErrors.push("Please select a workflow");
		}
		if (targetType === "agent" && !agentId) {
			newErrors.push("Please select an agent");
		}
		setErrors(newErrors);
		return newErrors.length === 0;
	};

	const handleSubmit = async (e: React.FormEvent) => {
		e.preventDefault();
		if (isLoading || !validateForm()) return;

		try {
			const cleanedMapping = cleanInputMapping(inputMapping);

			await createMutation.mutateAsync({
				params: {
					path: { source_id: sourceId },
				},
				body: {
					target_type: targetType,
					workflow_id:
						targetType === "workflow" ? workflowId : undefined,
					agent_id: targetType === "agent" ? agentId : undefined,
					event_type: eventType.trim() || undefined,
					input_mapping:
						targetType === "workflow" ? cleanedMapping : undefined,
					// eslint-disable-next-line @typescript-eslint/no-explicit-any
				} as any,
			});

			toast.success("Subscription created");
			onOpenChange(false);
			onSuccess?.();
		} catch (error) {
			console.error("Failed to create subscription:", error);
			setErrors([
				"Could not add the subscription. Your entries are saved here; please retry.",
			]);
			toast.error("Failed to create subscription");
		}
	};

	return (
		<form onSubmit={handleSubmit}>
			<fieldset disabled={isLoading} className="min-w-0">
				<DialogHeader>
					<DialogTitle>Add Subscription</DialogTitle>
					<DialogDescription>
						Subscribe a workflow or agent to receive events from
						this source.
					</DialogDescription>
				</DialogHeader>

				<div className="space-y-4 py-4">
					{errors.length > 0 && (
						<Alert variant="destructive">
							<AlertCircle className="h-4 w-4" />
							<AlertDescription>
								<ul className="list-disc list-inside">
									{errors.map((error, i) => (
										<li key={i}>{error}</li>
									))}
								</ul>
							</AlertDescription>
						</Alert>
					)}

					{/* Target Type */}
					<div className="space-y-2">
						<Label htmlFor={`${formId}-target`}>Target Type</Label>
						<Select
							disabled={isLoading}
							value={targetType}
							onValueChange={(v) => {
								setTargetType(v as "workflow" | "agent");
								setWorkflowId("");
								setAgentId("");
								setInputMapping({});
							}}
						>
							<SelectTrigger
								id={`${formId}-target`}
								className="min-h-11 w-full"
							>
								<SelectValue />
							</SelectTrigger>
							<SelectContent>
								<SelectItem value="workflow">
									Workflow
								</SelectItem>
								<SelectItem value="agent">Agent</SelectItem>
							</SelectContent>
						</Select>
					</div>

					{/* Workflow Selector */}
					{targetType === "workflow" && (
						<div className="space-y-2">
							<Label htmlFor={`${formId}-workflow`}>
								Workflow
							</Label>
							<Button
								type="button"
								variant="outline"
								className="min-h-11 h-auto w-full justify-start whitespace-normal text-left font-normal [overflow-wrap:anywhere]"
								aria-label={
									selectedWorkflow?.name
										? `Workflow: ${selectedWorkflow.name}`
										: "Select a workflow..."
								}
								id={`${formId}-workflow`}
								aria-haspopup="dialog"
								disabled={isLoading}
								onClick={() => setWorkflowDialogOpen(true)}
							>
								{selectedWorkflow?.name ||
									"Select a workflow..."}
							</Button>
							<WorkflowSelectorDialog
								open={workflowDialogOpen}
								onOpenChange={setWorkflowDialogOpen}
								entityRoles={[]}
								mode="single"
								selectedWorkflowIds={
									workflowId ? [workflowId] : []
								}
								onSelect={handleWorkflowSelect}
								title="Select Workflow"
								description="Choose a workflow to receive events from this source."
							/>
							<p className="text-sm text-muted-foreground">
								The workflow will receive the event data as
								input parameters.
							</p>
						</div>
					)}

					{/* Agent Selector */}
					{targetType === "agent" && (
						<div className="space-y-2">
							<Label htmlFor={`${formId}-agent`}>Agent</Label>
							<Button
								type="button"
								variant="outline"
								className="min-h-11 h-auto w-full justify-start whitespace-normal text-left font-normal [overflow-wrap:anywhere]"
								aria-label={
									agents.find((a) => a.id === agentId)?.name
										? `Agent: ${agents.find((a) => a.id === agentId)?.name}`
										: "Select an agent..."
								}
								id={`${formId}-agent`}
								aria-haspopup="dialog"
								disabled={isLoading}
								onClick={() => setAgentDialogOpen(true)}
							>
								{agents.find((a) => a.id === agentId)?.name ||
									"Select an agent..."}
							</Button>
							<AgentSelectorDialog
								open={agentDialogOpen}
								onOpenChange={setAgentDialogOpen}
								selectedAgentId={agentId || null}
								onSelect={setAgentId}
							/>
							<p className="text-sm text-muted-foreground">
								The agent will run autonomously with the event
								data as input.
							</p>
						</div>
					)}

					{/* Event Type Filter (optional) */}
					<div className="space-y-2">
						<Label htmlFor={`${formId}-event`}>
							Event Type Filter (optional)
						</Label>
						<Input
							id={`${formId}-event`}
							className="min-h-11"
							value={eventType}
							onChange={(e) => setEventType(e.target.value)}
							placeholder="e.g., ticket.created"
						/>
						<p className="text-sm text-muted-foreground">
							Only trigger the selected target for events matching
							this type. Leave empty to receive all events.
						</p>
					</div>

					{/* Input Mapping (shown when workflow has parameters) */}
					{targetType === "workflow" &&
						selectedWorkflow?.parameters &&
						selectedWorkflow.parameters.length > 0 && (
							<div className="space-y-3">
								<div className="border-t pt-3">
									<Label className="text-sm font-medium">
										Input Mapping (Optional)
									</Label>
									<p className="text-sm text-muted-foreground mt-1">
										Map event data to workflow parameters
										using static values or{" "}
										<code className="bg-muted px-1 py-0.5 rounded text-sm">
											{"{{ template }}"}
										</code>{" "}
										expressions.
									</p>
								</div>
								<InputMappingForm
									parameters={selectedWorkflow.parameters}
									values={inputMapping}
									onChange={setInputMapping}
								/>
							</div>
						)}
				</div>

				<DialogFooter>
					<Button
						type="button"
						variant="outline"
						className="min-h-11"
						disabled={isLoading}
						onClick={() => onOpenChange(false)}
					>
						Cancel
					</Button>
					<Button
						type="submit"
						className="min-h-11"
						disabled={isLoading}
					>
						{isLoading && (
							<Loader2 className="mr-2 h-4 w-4 motion-safe:animate-spin" />
						)}
						Add Subscription
					</Button>
				</DialogFooter>
			</fieldset>
		</form>
	);
}

export function CreateSubscriptionDialog({
	open,
	onOpenChange,
	sourceId,
	onSuccess,
}: CreateSubscriptionDialogProps) {
	const createMutation = useCreateSubscription();
	return (
		<Dialog
			open={open}
			onOpenChange={(nextOpen) => {
				if (!createMutation.isPending) onOpenChange(nextOpen);
			}}
		>
			<DialogContent className="sm:max-w-[450px]">
				{open && (
					<CreateSubscriptionDialogContent
						createMutation={createMutation}
						onOpenChange={onOpenChange}
						sourceId={sourceId}
						onSuccess={onSuccess}
					/>
				)}
			</DialogContent>
		</Dialog>
	);
}
