import type { ConnectionPromptRequest } from "./provider";

export interface ConnectionRequiredError extends Error, ConnectionPromptRequest {
  name: "ConnectionRequiredError";
}

// The hosted factory and the installed binding are built independently.
// Recognition must work without a new constructor peer in existing Apps.
export function isConnectionRequiredError(error: unknown): error is ConnectionRequiredError {
  return error instanceof Error &&
    error.name === "ConnectionRequiredError" &&
    "connectionId" in error && typeof error.connectionId === "string" && !!error.connectionId &&
    "kind" in error && (error.kind === "integration" || error.kind === "mcp_server");
}
