import type { components } from "@/lib/v1";

export type UsageReportResponse = components["schemas"]["UsageReportResponse"];
export type UsageTrend = components["schemas"]["UsageTrend"];
export type WorkflowUsage = components["schemas"]["WorkflowUsage"];
export type ConversationUsage = components["schemas"]["ConversationUsage"];

export type UsageSource = "executions" | "chat" | "agents" | "all";
