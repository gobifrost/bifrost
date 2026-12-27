/**
 * Client-only types that extend or complement the API types
 */

import type { components } from "./v1";

// ==================== EXECUTION TYPES ====================

export interface ExecutionFilters {
	status?: components["schemas"]["ExecutionStatus"];
	workflow_name?: string;
	workflow_id?: string;
	start_date?: string;
	end_date?: string;
	limit?: number;
}

// ==================== FORM TYPES ====================

export type FormFieldType = components["schemas"]["FormFieldType"];
export type DataProviderInputMode =
	components["schemas"]["DataProviderInputMode"];
export type DataProviderInputConfig =
	components["schemas"]["DataProviderInputConfig"];

/**
 * Form field validation rules
 */
interface FormFieldValidation {
	pattern?: string | null;
	min?: number | null;
	max?: number | null;
	message?: string | null;
}

/**
 * Form field definition (input for creating/editing)
 */
export interface FormField extends Pick<
	components["schemas"]["FormRuntimeField"],
	"optional_provider_inputs"
> {
	name: string;
	label?: string | null;
	type: FormFieldType;
	required?: boolean;
	validation?: FormFieldValidation | null;
	data_provider_id?: string | null;
	has_dynamic_options?: boolean;
	data_provider_inputs?: Record<string, DataProviderInputConfig> | null;
	default_value?: unknown;
	placeholder?: string | null;
	help_text?: string | null;
	visibility_expression?: string | null;
	options?: Array<{ label: string; value: string }> | null;
	allowed_types?: string[] | null;
	multiple?: boolean | null;
	max_size_mb?: number | null;
	content?: string | null;
	allow_as_query_param?: boolean | null;
	auto_fill?: Record<string, string> | null;
}

/**
 * Form schema with field definitions
 */
export interface FormSchema {
	fields: FormField[];
	layout?: components["schemas"]["FormLayout"] | null;
}

// ==================== OAUTH STATUS ====================

export function getStatusLabel(status: string): string {
	switch (status) {
		case "completed":
			return "Connected";
		case "not_connected":
			return "Not Connected";
		case "waiting_callback":
			return "Waiting for Authorization";
		case "testing":
			return "Testing Connection";
		case "failed":
			return "Failed";
		default:
			return status;
	}
}

export function isExpired(expires_at?: string): boolean {
	if (!expires_at) return true;
	return new Date(expires_at) <= new Date();
}

export function expiresSoon(
	expires_at?: string,
	minutesThreshold: number = 45,
): boolean {
	if (!expires_at) return true;
	const expiresDate = new Date(expires_at);
	const thresholdDate = new Date(Date.now() + minutesThreshold * 60 * 1000);
	return expiresDate <= thresholdDate;
}
