/**
 * React Query hook for unified tools
 */

import { useQuery } from "@tanstack/react-query";
import { getTools, type ToolInfo } from "@/services/tools";

/**
 * Options for useToolsGrouped hook
 */
interface UseToolsGroupedOptions {
	/** Include deactivated workflow tools (for agent editor to show orphaned refs) */
	include_inactive?: boolean;
}

/**
 * Fetch all available tools (system + workflow), grouped by type
 */
export function useToolsGrouped(options?: UseToolsGroupedOptions) {
	const { data, ...rest } = useQuery({
		queryKey: ["tools", options?.include_inactive],
		queryFn: () => getTools(options?.include_inactive),
		staleTime: 5 * 60 * 1000, // 5 minutes
	});

	const grouped = {
		system: [] as ToolInfo[],
		workflow: [] as ToolInfo[],
	};

	if (data?.tools) {
		for (const tool of data.tools) {
			if (tool.type === "system") {
				grouped.system.push(tool);
			} else if (tool.type === "workflow") {
				grouped.workflow.push(tool);
			}
		}
	}

	return { data: grouped, ...rest };
}
