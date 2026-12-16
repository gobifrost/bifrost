import { useState } from "react";
import { Link } from "react-router-dom";
import {
	ArrowUpRight,
	CalendarCheck2,
	ChevronDown,
	Pause,
	Play,
} from "lucide-react";
import { $api } from "@/lib/api-client";
import { Button } from "@/components/ui/button";
import { runLabel, scheduleLabel } from "./RoutinesLibrary";

export function RoutineConfirmation({ routineId }: { routineId: string }) {
	const [expanded, setExpanded] = useState(false);
	const list = $api.useQuery("get", "/api/chat/routines", {});
	const pause = $api.useMutation(
		"post",
		"/api/chat/routines/{routine_id}/pause",
	);
	const resume = $api.useMutation(
		"post",
		"/api/chat/routines/{routine_id}/resume",
	);
	const row = list.data?.routines.find((item) => item.id === routineId);
	if (!row) {
		if (list.isError)
			return (
				<p className="mx-4 text-sm text-muted-foreground">
					Couldn’t load the schedule.{" "}
					<button
						type="button"
						className="underline"
						onClick={() => void list.refetch()}
					>
						Retry
					</button>
				</p>
			);
		return (
			<p className="mx-4 text-sm text-muted-foreground">
				{list.isFetching ? "Loading schedule…" : "Routine removed"}
			</p>
		);
	}
	const active = Boolean(row.next_run_at);
	const mutation = active ? pause : resume;
	const action = active ? "Pause" : "Resume";
	const status = active ? "Scheduled" : runLabel(row);
	return (
		<div className="mx-4 mb-5 mt-2 max-w-lg overflow-hidden rounded-xl border bg-card shadow-sm">
			<button
				type="button"
				aria-expanded={expanded}
				onClick={() => setExpanded(!expanded)}
				className="group flex w-full items-center gap-3 px-4 py-3 text-left transition-colors hover:bg-muted/50 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
			>
				<span className="grid size-10 shrink-0 place-items-center rounded-xl bg-primary/10 text-primary">
					<CalendarCheck2 className="size-5" strokeWidth={1.65} />
				</span>
				<span className="grid min-w-0 flex-1 gap-1">
					<span className="flex flex-wrap items-center gap-x-2 gap-y-1">
						<span className="truncate text-sm font-semibold">
							{row.name}
						</span>
						<span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
							<span
								className={
									active
										? "size-1.5 rounded-full bg-primary"
										: "size-1.5 rounded-full bg-muted-foreground"
								}
							/>
							{status}
						</span>
					</span>
					<span className="text-xs text-muted-foreground">
						{scheduleLabel(row)}
					</span>
				</span>
				<ChevronDown className="size-4 shrink-0 text-muted-foreground transition-transform group-aria-expanded:rotate-180" />
			</button>
			{expanded && (
				<div className="grid gap-3 border-t px-4 py-3">
					<p className="whitespace-pre-wrap break-words text-sm">
						{row.instructions}
					</p>
					{active && (
						<span className="text-xs text-muted-foreground">
							{runLabel(row)}
						</span>
					)}
					<div className="flex flex-wrap items-center gap-2">
						<Button asChild variant="outline" size="sm">
							<Link to={`/chat/${row.conversation_id}`}>
								Open Chat <ArrowUpRight />
							</Link>
						</Button>
						{!row.ended_at && (
							<Button
								variant="ghost"
								size="sm"
								disabled={
									pause.isPending ||
									resume.isPending ||
									(!active && !list.data?.can_schedule)
								}
								onClick={() =>
									mutation.mutate(
										{
											params: {
												path: { routine_id: row.id },
											},
										},
										{
											onSuccess: () =>
												void list.refetch(),
										},
									)
								}
							>
								{active ? <Pause /> : <Play />} {action}
							</Button>
						)}
						<Link
							className="ml-auto text-xs text-muted-foreground hover:underline"
							to="/chat/routines"
						>
							Manage Routines
						</Link>
					</div>
					{mutation.isError && (
						<p role="alert" className="text-sm text-destructive">
							Couldn’t {action.toLowerCase()} this routine. Check
							the schedule in Routines.
						</p>
					)}
				</div>
			)}
		</div>
	);
}
