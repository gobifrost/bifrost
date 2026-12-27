/**
 * React hooks for passkey management
 *
 * Provides hooks for:
 * - Checking browser support
 * - Registering passkeys
 * - Listing/deleting passkeys
 */

import { useState, useEffect } from "react";
import { useQueryClient, useQuery, useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import {
	supportsPasskeys,
	supportsPasskeyAutofill,
	registerPasskey,
	getPasskeys,
	deletePasskey,
} from "@/services/passkeys";

// =============================================================================
// Feature Detection Hook
// =============================================================================

export interface PasskeySupportStatus {
	supported: boolean;
	autofillSupported: boolean;
	isLoading: boolean;
}

/**
 * Hook to check if the browser supports passkeys
 */
export function usePasskeySupport(): PasskeySupportStatus {
	const [status, setStatus] = useState<PasskeySupportStatus>({
		supported: false,
		autofillSupported: false,
		isLoading: true,
	});

	useEffect(() => {
		async function checkSupport() {
			let supported = false;
			try {
				supported = supportsPasskeys();
				const autofillSupported = supported
					? await supportsPasskeyAutofill()
					: false;
				setStatus({
					supported,
					autofillSupported,
					isLoading: false,
				});
			} catch (error) {
				console.error("[usePasskeys] Capability check failed:", error);
				setStatus({ supported, autofillSupported: false, isLoading: false });
			}
		}
		void checkSupport();
	}, []);

	return status;
}

// =============================================================================
// Passkey List Hook
// =============================================================================

const PASSKEYS_QUERY_KEY = ["passkeys"];

/**
 * Hook to fetch and manage user's passkeys
 */
export function usePasskeyList() {
	return useQuery({
		queryKey: PASSKEYS_QUERY_KEY,
		queryFn: getPasskeys,
		staleTime: 30000, // 30 seconds
	});
}

// =============================================================================
// Register Passkey Hook
// =============================================================================

interface RegisterPasskeyOptions {
	/** Disable when the caller renders persistent error feedback. */
	showErrorToast?: boolean;
	onSuccess?: (passkey: { passkey_id: string; name: string }) => void;
	onError?: (error: Error) => void;
}

/**
 * Hook to register a new passkey
 */
export function useRegisterPasskey(options: RegisterPasskeyOptions = {}) {
	const queryClient = useQueryClient();

	return useMutation({
		mutationFn: async (deviceName?: string) => {
			return registerPasskey(deviceName);
		},
		onSuccess: (result) => {
			queryClient.invalidateQueries({ queryKey: PASSKEYS_QUERY_KEY });
			toast.success("Passkey registered", {
				description: `"${result.name}" has been added to your account`,
			});
			options.onSuccess?.({
				passkey_id: result.passkey_id,
				name: result.name,
			});
		},
		onError: (error: Error) => {
			if (options.showErrorToast !== false) {
				toast.error("Failed to register passkey", {
					description: error.message,
				});
			}
			options.onError?.(error);
		},
	});
}

// =============================================================================
// Delete Passkey Hook
// =============================================================================

interface DeletePasskeyOptions {
	/** Disable when the caller renders persistent error feedback. */
	showErrorToast?: boolean;
	onSuccess?: () => void;
	onError?: (error: Error) => void;
}

/**
 * Hook to delete a passkey
 */
export function useDeletePasskey(options: DeletePasskeyOptions = {}) {
	const queryClient = useQueryClient();

	return useMutation({
		mutationFn: deletePasskey,
		onSuccess: () => {
			queryClient.invalidateQueries({ queryKey: PASSKEYS_QUERY_KEY });
			toast.success("Passkey removed", {
				description: "The passkey has been removed from your account",
			});
			options.onSuccess?.();
		},
		onError: (error: Error) => {
			if (options.showErrorToast !== false) {
				toast.error("Failed to remove passkey", {
					description: error.message,
				});
			}
			options.onError?.(error);
		},
	});
}
