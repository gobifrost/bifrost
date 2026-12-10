import { useQueryClient } from "@tanstack/react-query";
import { $api } from "@/lib/api-client";

const settingsPath = "/auth/magic-link/settings";

export function useMagicLoginSettings() {
	const queryClient = useQueryClient();
	const settings = $api.useQuery("get", settingsPath);
	const save = $api.useMutation("put", settingsPath, {
		onSuccess: (data) => {
			queryClient.setQueryData(["get", settingsPath], data);
		},
	});
	return { settings, save };
}
