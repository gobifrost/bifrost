import { useEffect, useState } from "react";
import { authFetch } from "@/lib/api-client";
import type { components } from "@/lib/v1";

type CronValidationResult = components["schemas"]["CronValidationResponse"];

export const COMMON_TIMEZONES = [
	"UTC",
	"America/New_York",
	"America/Chicago",
	"America/Denver",
	"America/Los_Angeles",
	"America/Phoenix",
	"Europe/London",
	"Europe/Paris",
	"Europe/Berlin",
	"Asia/Tokyo",
	"Asia/Shanghai",
	"Australia/Sydney",
	"Pacific/Auckland",
];

/**
 * Validate a schedule against the server once typing pauses. Returns null until
 * there is a result for exactly this expression and timezone.
 */
export function useCronValidation(
	cronExpression: string,
	timezone: string,
	enabled: boolean,
): CronValidationResult | null {
	const [validation, setValidation] = useState<{
		expression: string;
		timezone: string;
		result: CronValidationResult;
	} | null>(null);

	// Ignore and cancel validation for a previous expression or timezone.
	useEffect(() => {
		const expression = cronExpression.trim();
		if (!enabled || !expression) return;
		let active = true;
		const controller = new AbortController();
		const timer = setTimeout(async () => {
			try {
				const response = await authFetch("/api/schedules/validate", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({ expression, timezone }),
					signal: controller.signal,
				});
				if (!response.ok) throw new Error("Validation request failed");
				const result: CronValidationResult = await response.json();
				if (active) setValidation({ expression, timezone, result });
			} catch {
				if (active)
					setValidation({
						expression,
						timezone,
						result: {
							valid: false,
							human_readable: "Could not validate schedule",
							error: "Unable to connect to the validation service",
						},
					});
			}
		}, 500);
		return () => {
			active = false;
			clearTimeout(timer);
			controller.abort();
		};
	}, [cronExpression, timezone, enabled]);

	return validation?.expression === cronExpression.trim() &&
		validation.timezone === timezone
		? validation.result
		: null;
}
