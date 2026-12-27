import { createContext, useContext } from "react";

export const WorkspaceNavigationContext = createContext<{
	openMobileNavigation: () => void;
} | null>(null);

export function useWorkspaceNavigation() {
	return useContext(WorkspaceNavigationContext);
}
