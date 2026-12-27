import { usePresentationStore } from "@/stores/presentationStore";
import type { ReactNode, RefObject } from "react";
import { ConfirmActionDialog } from "@/components/common/ConfirmActionDialog";

type Mode = "disable" | "delete" | "delete-identity" | "reset-mfa" | "sign-out";

const COPY: Record<
	Mode,
	{
		title: string;
		description: (name: string) => ReactNode;
		errorTitle: string;
		action: string;
		pending: string;
		destructive: boolean;
	}
> = {
	disable: {
		title: "Disable User",
		description: (name) => (
			<>
				Disable “{name}”? They will lose access to the platform. You can
				re-enable them later.
			</>
		),
		errorTitle: "User could not be disabled",
		action: "Disable",
		pending: "Disabling…",
		destructive: true,
	},
	delete: {
		title: "Permanently Delete User",
		description: (name) => (
			<>
				Permanently delete “{name}”? This cannot be undone. The user and
				their associated data will be removed.
			</>
		),
		errorTitle: "User could not be deleted",
		action: "Permanently Delete",
		pending: "Deleting…",
		destructive: true,
	},
	"delete-identity": {
		title: "Delete Identity",
		description: (name) => (
			<>
				Permanently delete “{name}”? This cannot be undone. An identity
				that workflows run as can't be deleted until they run as
				another.
			</>
		),
		errorTitle: "Identity could not be deleted",
		action: "Delete Identity",
		pending: "Deleting…",
		destructive: true,
	},
	"reset-mfa": {
		title: "Reset MFA",
		description: (name) => (
			<>
				Removes {name}’s authenticator app, recovery codes, passkeys and
				remembered devices, and signs them out everywhere. They’ll set
				up MFA again at their next sign-in.
			</>
		),
		errorTitle: "MFA could not be reset",
		action: "Reset MFA",
		pending: "Resetting…",
		destructive: true,
	},
	"sign-out": {
		title: "Sign Out of All Devices",
		description: (name) => (
			<>
				Signs {name} out on every device. They can sign in again right
				away.
			</>
		),
		errorTitle: "User could not be signed out",
		action: "Sign Out Everywhere",
		pending: "Signing out…",
		destructive: false,
	},
};

export function UserAccountActionDialog({
	mode,
	name,
	onOpenChange,
	onConfirm,
	returnFocusRef,
}: {
	mode: Mode;
	name: string;
	onOpenChange: (open: boolean) => void;
	onConfirm: () => Promise<void>;
	returnFocusRef?: RefObject<HTMLElement | null>;
}) {
	const presentationMode = usePresentationStore((state) => state.enabled);
	const copy = COPY[mode];
	return (
		<ConfirmActionDialog
			title={copy.title}
			description={copy.description(
				presentationMode
					? mode === "delete-identity"
						? "this identity"
						: "this user"
					: name,
			)}
			errorTitle={copy.errorTitle}
			action={copy.action}
			pendingAction={copy.pending}
			destructive={copy.destructive}
			onConfirm={onConfirm}
			onOpenChange={onOpenChange}
			returnFocusRef={returnFocusRef}
		/>
	);
}
