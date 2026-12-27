/**
 * Package management API calls
 */

import { apiClient } from "@/lib/api-client";
import type { components } from "@/lib/v1";

// Type aliases for cleaner code
export type InstalledPackage = components["schemas"]["InstalledPackage"];
export type PackageUpdate = components["schemas"]["PackageUpdate"];
type InstallPackageRequest =
	components["schemas"]["InstallPackageRequest"];
export type InstalledPackagesResponse =
	components["schemas"]["InstalledPackagesResponse"];
export type PackageUpdatesResponse =
	components["schemas"]["PackageUpdatesResponse"];

/**
 * Standalone function to list all installed packages
 * Use this for imperative calls outside of React components
 */
export async function listPackages(): Promise<InstalledPackagesResponse> {
	const { data, error } = await apiClient.GET("/api/packages");
	if (error) throw new Error(`Failed to list packages: ${error}`);
	return data!;
}

/**
 * Standalone function to check for available updates
 * Use this for imperative calls outside of React components
 */
export async function checkUpdates(): Promise<PackageUpdatesResponse> {
	const { data, error } = await apiClient.GET("/api/packages/updates");
	if (error) throw new Error(`Failed to check updates: ${error}`);
	return data!;
}

/**
 * Standalone function to install a package
 * Use this for imperative calls outside of React components
 *
 * Updates requirements.txt and broadcasts a recycle signal to workers.
 * Returns immediately — worker recycling happens asynchronously.
 *
 * @param packageName - Name of package to install (optional - if not provided, recycles from requirements.txt)
 * @param version - Optional version to install (e.g., "2.31.0")
 */
export async function installPackage(packageName?: string, version?: string) {
	const body: InstallPackageRequest = {
		package_name: packageName ?? null,
		version: version ?? null,
	};

	const { data, error } = await apiClient.POST("/api/packages/install", {
		body,
	});

	if (error) throw new Error(`Failed to install package: ${error}`);
	return data;
}
