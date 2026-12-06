import { renderHook, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import {
	notifyWorkloadIdentitiesChanged,
	useWorkloadIdentityChanges,
} from "./useWorkloadIdentityChanges";

it("notifies an existing picker about registration in a separate tab", async () => {
	const refresh = vi.fn();
	const subscription = renderHook(() => useWorkloadIdentityChanges(refresh));

	notifyWorkloadIdentitiesChanged();

	await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
	subscription.unmount();
});
