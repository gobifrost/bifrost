/**
 * Branding API calls for the branding settings page.
 *
 * `OrgScopeContext` loads and applies the branding shown in the app.
 */

import { apiClient } from "@/lib/api-client";
import type { components } from "@/lib/v1";

// Re-export types for convenience
export type BrandingSettings_API = components["schemas"]["BrandingSettings"];
export type BrandingUpdateRequest =
	components["schemas"]["BrandingUpdateRequest"];

/**
 * Get current branding settings (public endpoint)
 */
export async function getBranding(): Promise<BrandingSettings_API | null> {
	const { data, error } = await apiClient.GET("/api/branding", {});

	if (error) {
		throw new Error(
			typeof error === "object" && "message" in error
				? (error as { message?: string }).message ||
						"Failed to load branding"
				: "Failed to load branding",
		);
	}

	return data || null;
}

/**
 * Update branding settings (superuser only)
 */
export async function updateBranding(
	settings: BrandingUpdateRequest,
): Promise<BrandingSettings_API> {
	const { data, error } = await apiClient.PUT("/api/branding", {
		body: settings,
	});

	if (error) {
		throw new Error(
			typeof error === "object" && "message" in error
				? (error as { message?: string }).message ||
						"Failed to update branding"
				: "Failed to update branding",
		);
	}

	return data;
}

/**
 * Upload logo (superuser only)
 */
export async function uploadLogo(
	type: "square" | "rectangle",
	file: File,
): Promise<void> {
	const formData = new FormData();
	formData.append("file", file);

	const { error } = await apiClient.POST("/api/branding/logo/{logo_type}", {
		params: { path: { logo_type: type } },
		body: formData as unknown as { file: string },
	});

	if (error) {
		throw new Error(
			`Failed to upload ${type} logo: ${
				typeof error === "object" &&
				error !== null &&
				"message" in error
					? (error as { message?: string }).message
					: "Unknown error"
			}`,
		);
	}
}

/**
 * Reset logo to default (superuser only)
 */
export async function resetLogo(
	type: "square" | "rectangle",
): Promise<BrandingSettings_API> {
	const { data, error } = await apiClient.DELETE(
		"/api/branding/logo/{logo_type}",
		{
			params: { path: { logo_type: type } },
		},
	);

	if (error) {
		throw new Error(
			`Failed to reset ${type} logo: ${
				typeof error === "object" &&
				error !== null &&
				"message" in error
					? (error as { message?: string }).message
					: "Unknown error"
			}`,
		);
	}

	return data;
}

/**
 * Reset primary color to default (superuser only)
 */
export async function resetColor(): Promise<BrandingSettings_API> {
	const { data, error } = await apiClient.DELETE("/api/branding/color", {});

	if (error) {
		throw new Error(
			`Failed to reset primary color: ${
				typeof error === "object" &&
				error !== null &&
				"message" in error
					? (error as { message?: string }).message
					: "Unknown error"
			}`,
		);
	}

	return data;
}

/**
 * Reset application name to default (superuser only)
 */
export async function resetApplicationName(): Promise<BrandingSettings_API> {
	const { data, error } = await apiClient.DELETE(
		"/api/branding/application-name",
		{},
	);

	if (error) {
		throw new Error(
			`Failed to reset application name: ${
				typeof error === "object" &&
				error !== null &&
				"message" in error
					? (error as { message?: string }).message
					: "Unknown error"
			}`,
		);
	}

	return data;
}
