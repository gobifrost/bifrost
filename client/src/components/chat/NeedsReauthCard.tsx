import { ConnectionPrompt } from "@/components/connections/PersonalConnections";

export interface NeedsReauthMetadata {
	kind?: "integration" | "mcp_server";
	reauth_url?: string;
	connection_id?: string;
	tool_name?: string;
	connection_name?: string;
	provider_display_name?: string;
	reason?: "connect" | "reconnect";
	requirement_ref?: string;
}

interface NeedsReauthCardProps {
	metadata: NeedsReauthMetadata;
	onConnected?: () => void;
}

/** Detect a needs_reauth payload on an arbitrary tool_result blob. */
export function extractNeedsReauth(
	toolResult: unknown,
): NeedsReauthMetadata | null {
	if (!toolResult || typeof toolResult !== "object") return null;
	const r = toolResult as Record<string, unknown>;
	if (r.error_type !== "needs_reauth") return null;
	// Workflow tools wrap their details in an execution receipt. MCP tools
	// put the same connection fields directly on the tool metadata.
	const receipt = (r.metadata ?? r) as Record<string, unknown>;
	const meta = (receipt.details ?? receipt) as Record<string, unknown>;
	return {
		kind:
			meta.kind === "integration" || meta.kind === "mcp_server"
				? meta.kind
				: undefined,
		reauth_url:
			typeof meta.reauth_url === "string" ? meta.reauth_url : undefined,
		connection_id:
			typeof meta.connection_id === "string"
				? meta.connection_id
				: undefined,
		tool_name:
			typeof meta.tool_name === "string" ? meta.tool_name : undefined,
		connection_name:
			typeof meta.connection_name === "string"
				? meta.connection_name
				: undefined,
		provider_display_name:
			typeof meta.provider_display_name === "string"
				? meta.provider_display_name
				: undefined,
		reason:
			meta.reason === "connect" || meta.reason === "reconnect"
				? meta.reason
				: undefined,
		requirement_ref:
			typeof meta.requirement_ref === "string"
				? meta.requirement_ref
				: undefined,
	};
}

export function NeedsReauthCard({
	metadata,
	onConnected,
}: NeedsReauthCardProps) {
	if (!metadata.connection_id) return null;
	return (
		<div data-testid="needs-reauth-card" className="mx-4 my-2 min-w-0 space-y-2">
			<ConnectionPrompt
				connectionId={metadata.connection_id}
				kind={metadata.kind ?? "mcp_server"}
				onConnected={onConnected}
			/>
			<p className="text-xs text-muted-foreground">
				Signing in won’t repeat this action. Review the last step before
				trying again.
			</p>
		</div>
	);
}
