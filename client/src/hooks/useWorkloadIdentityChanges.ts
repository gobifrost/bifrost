import { useEffect } from "react";

const CHANNEL = "bifrost-workload-identities";

export function notifyWorkloadIdentitiesChanged() {
	const channel = new BroadcastChannel(CHANNEL);
	try {
		channel.postMessage("registered");
	} finally {
		channel.close();
	}
}

export function useWorkloadIdentityChanges(
	onChange: () => void,
	enabled = true,
) {
	useEffect(() => {
		if (!enabled) return;
		const channel = new BroadcastChannel(CHANNEL);
		channel.addEventListener("message", onChange);
		return () => channel.close();
	}, [enabled, onChange]);
}
