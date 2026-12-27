import { useId } from "react";
import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";

interface ConnectionTool {
	id: string;
	tool_name: string;
	tool_schema?: Record<string, unknown>;
	enabled: boolean;
	disabled_reason?: string | null;
}

function ToolRecord({
	tool,
	enabled,
	onChange,
}: {
	tool: ConnectionTool;
	enabled: boolean;
	onChange: (enabled: boolean) => void;
}) {
	const id = useId();
	const requiresReview =
		!tool.enabled &&
		tool.disabled_reason?.toLowerCase().includes("admin approval") === true;
	const inputContract = tool.tool_schema?.inputSchema ?? {};
	return (
		<li className="min-w-0 border-b py-3 last:border-b-0">
			<div className="flex min-w-0 items-start gap-3">
				<div className="flex min-h-11 shrink-0 items-center">
					<Checkbox
						id={id}
						checked={enabled}
						onCheckedChange={(value) => onChange(value === true)}
						aria-describedby={
							tool.disabled_reason ? `${id}-reason` : undefined
						}
					/>
				</div>
				<div className="min-w-0 flex-1">
					<Label
						htmlFor={id}
						className="flex min-h-11 cursor-pointer items-center font-mono text-sm [overflow-wrap:anywhere]"
					>
						{tool.tool_name}
					</Label>
					{requiresReview && (
						<>
							<Badge variant="warning" className="mt-1">
								Review Required
							</Badge>
							<details
								open
								className="mt-2 rounded-md border bg-muted/30 px-3 py-2"
							>
								<summary className="cursor-pointer text-sm font-medium">
									Review Input Contract
								</summary>
								<pre
									aria-label={`Input contract for ${tool.tool_name}`}
									className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words font-mono text-xs"
								>
									{JSON.stringify(inputContract, null, 2)}
								</pre>
							</details>
						</>
					)}
					{tool.disabled_reason && (
						<p
							id={`${id}-reason`}
							className="text-sm text-muted-foreground [overflow-wrap:anywhere]"
						>
							{tool.disabled_reason}
						</p>
					)}
				</div>
			</div>
		</li>
	);
}

export function ConnectionToolCatalog({
	tools,
	enabledMap,
	onChange,
}: {
	tools: ConnectionTool[];
	enabledMap: Record<string, boolean>;
	onChange: (id: string, enabled: boolean) => void;
}) {
	const reviewCount = tools.filter(
		(tool) =>
			!tool.enabled &&
			tool.disabled_reason?.toLowerCase().includes("admin approval") ===
				true,
	).length;
	return (
		<>
			{reviewCount > 0 && (
				<p className="text-sm text-muted-foreground">
					{reviewCount}{" "}
					{reviewCount === 1 ? "tool requires" : "tools require"}{" "}
					review. Select each approved tool and save before agents can
					use it.
				</p>
			)}
			<ul aria-label="Connection tools" className="min-w-0">
				{tools.map((tool) => (
					<ToolRecord
						key={tool.id}
						tool={tool}
						enabled={enabledMap[tool.id] ?? tool.enabled}
						onChange={(enabled) => onChange(tool.id, enabled)}
					/>
				))}
			</ul>
		</>
	);
}
