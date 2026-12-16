import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { apiClient } from "@/lib/api-client";
import {
	observePlatformJob,
	TERMINAL_PLATFORM_JOB_STATUSES,
	type PlatformJob,
	type PlatformJobObservation,
} from "@/services/platformJobs";
import { webSocketService } from "@/services/websocket";

// Opening an old conversation can fill missing metadata. Never sweep the
// sidebar or make reading messages wait for a model response.
export function useChatPresentation(id: string | undefined) {
	const queryClient = useQueryClient();
	useEffect(() => {
		if (!id) return;
		let finished = false;
		let unsubscribe: (() => void) | undefined;
		let observation: PlatformJobObservation | undefined;
		const close = () => {
			finished = true;
			unsubscribe?.();
			observation?.cancel();
		};
		const refresh = () => {
			if (finished) return;
			close();
			void queryClient.invalidateQueries({
				queryKey: ["get", "/api/chat/conversations"],
			});
			void queryClient.invalidateQueries({
				queryKey: [
					"get",
					"/api/chat/conversations/{conversation_id}",
					{ params: { path: { conversation_id: id } } },
				],
			});
		};
		const update = (job: PlatformJob) => {
			if (TERMINAL_PLATFORM_JOB_STATUSES.has(job.status)) refresh();
		};
		async function fill() {
			if (finished || !id) return;
			const { data, error } = await apiClient.POST(
				"/api/chat/conversations/{conversation_id}/presentation",
				{
					params: { path: { conversation_id: id } },
				},
			);
			if (finished || error) return;
			if (!data) return refresh();
			unsubscribe = webSocketService.onPlatformJobUpdate(
				data.job_id,
				update,
			);
			observation = observePlatformJob(data.job_id, update);
			await observation.promise;
		}
		queueMicrotask(
			() =>
				void fill().catch(() => {
					if (!finished)
						console.warn("Could not refresh Chat details");
				}),
		);
		return close;
	}, [id, queryClient]);
}
