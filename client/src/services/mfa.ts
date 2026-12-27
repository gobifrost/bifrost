/**
 * MFA service for managing two-factor authentication
 */

import { authFetch } from "@/lib/api-client";
import type { components } from "@/lib/v1";

// Re-export types from generated schema
export type MFAStatus = components["schemas"]["MFAStatusResponse"];
export type MFASetupResponse = components["schemas"]["src__routers__mfa__MFASetupResponse"];
type MFAVerifyResponse = components["schemas"]["MFAVerifyResponse"];
type MFARemoveRequest = components["schemas"]["MFARemoveRequest"];
type RecoveryCodesResponse = components["schemas"]["RecoveryCodesResponse"];

/**
 * Get MFA status for current user
 */
async function getMFAStatus(): Promise<MFAStatus> {
	const response = await authFetch("/auth/mfa/status");
	if (!response.ok) {
		const error = await response.json().catch(() => ({}));
		throw new Error(error.detail || "Failed to get MFA status");
	}
	return response.json();
}

/**
 * Start TOTP setup
 */
async function setupTOTP(): Promise<MFASetupResponse> {
	const response = await authFetch("/auth/mfa/totp/setup", {
		method: "POST",
	});
	if (!response.ok) {
		const error = await response.json().catch(() => ({}));
		throw new Error(error.detail || "Failed to initialize TOTP setup");
	}
	return response.json();
}

/**
 * Verify TOTP setup with code
 */
async function verifyTOTPSetup(
	code: string,
): Promise<MFAVerifyResponse> {
	const response = await authFetch("/auth/mfa/totp/verify", {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify({ code }),
	});
	if (!response.ok) {
		const error = await response.json().catch(() => ({}));
		throw new Error(error.detail || "Invalid verification code");
	}
	return response.json();
}

/**
 * Remove MFA
 */
async function removeMFA(params: MFARemoveRequest): Promise<void> {
	const response = await authFetch("/auth/mfa", {
		method: "DELETE",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify(params),
	});
	if (!response.ok) {
		const error = await response.json().catch(() => ({}));
		throw new Error(error.detail || "Failed to remove MFA");
	}
}

/**
 * Regenerate recovery codes
 */
async function regenerateRecoveryCodes(
	mfaCode: string,
): Promise<RecoveryCodesResponse> {
	const response = await authFetch("/auth/mfa/recovery-codes/regenerate", {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify({ mfa_code: mfaCode }),
	});
	if (!response.ok) {
		const error = await response.json().catch(() => ({}));
		throw new Error(error.detail || "Failed to regenerate recovery codes");
	}
	return response.json();
}

export const mfaService = {
	getMFAStatus,
	setupTOTP,
	verifyTOTPSetup,
	removeMFA,
	regenerateRecoveryCodes,
};
