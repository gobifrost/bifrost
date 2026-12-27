import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
	ArrowLeft,
	ArrowUpRight,
	CalendarClock,
	Clock3,
	LockKeyhole,
	Moon,
	Pause,
	Pencil,
	Play,
	Plus,
	Sun,
	Sunrise,
	Trash2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { useAgents } from "@/hooks/useAgents";
import { $api } from "@/lib/api-client";
import type { components } from "@/lib/v1";

type Definition = components["schemas"]["RoutineDefinition"];
const cadences: Record<Definition["cadence"], string> = {
	once: "Once",
	hourly: "Every Hour",
	daily: "Every Day",
	weekdays: "Weekdays",
	monday: "Mondays",
	tuesday: "Tuesdays",
	wednesday: "Wednesdays",
	thursday: "Thursdays",
	friday: "Fridays",
	saturday: "Saturdays",
	sunday: "Sundays",
};

function newRoutine(): Definition {
	return {
		name: "",
		instructions: "",
		local_time: "08:00",
		cadence: "weekdays",
		timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
	};
}

export function scheduleLabel(row: Definition) {
	const [hour, minute] = row.local_time.split(":").map(Number);
	const time = new Date(2000, 0, 1, hour, minute).toLocaleTimeString([], {
		hour: "numeric",
		minute: "2-digit",
	});
	const zone = row.timezone.replaceAll("_", " ");
	if (row.cadence === "hourly")
		return `Every hour at :${row.local_time.slice(3)} · ${zone}`;
	const day = row.run_date
		? new Date(row.run_date + "T12:00").toLocaleDateString([], {
				month: "short",
				day: "numeric",
				year: "numeric",
			})
		: cadences[row.cadence];
	return `${day} at ${time} · ${zone}`;
}

export function runLabel(row: components["schemas"]["RoutinePublic"]) {
	if (row.next_run_at) {
		return (
			"Next " +
			new Date(row.next_run_at).toLocaleString([], {
				month: "short",
				day: "numeric",
				hour: "numeric",
				minute: "2-digit",
				timeZone: row.timezone,
			})
		);
	}
	if (!row.ended_at) return "Paused";
	if (!row.last_run_status) return "Missed";
	const status = row.last_run_status.replaceAll("_", " ");
	return status[0].toUpperCase() + status.slice(1);
}

function ScheduleFields({
	draft,
	onChange,
}: {
	draft: Definition;
	onChange: (value: Definition) => void;
}) {
	const once = draft.cadence === "once";
	const hourly = draft.cadence === "hourly";
	return (
		<div className="grid grid-cols-2 items-end gap-3 sm:flex">
			<div className="grid min-w-0 gap-2 sm:flex-1">
				<Label htmlFor="routine-repeat">Repeat</Label>
				<Select
					value={draft.cadence}
					onValueChange={(value) => {
						const cadence = value as Definition["cadence"];
						onChange({
							...draft,
							cadence,
							run_date: null,
							local_time:
								cadence === "hourly"
									? "00:" +
										(draft.local_time.slice(3) || "00")
									: hourly
										? "08:" + draft.local_time.slice(3)
										: draft.local_time,
						});
					}}
				>
					<SelectTrigger id="routine-repeat" className="w-full">
						<SelectValue />
					</SelectTrigger>
					<SelectContent>
						{Object.entries(cadences).map(([value, label]) => (
							<SelectItem key={value} value={value}>
								{label}
							</SelectItem>
						))}
					</SelectContent>
				</Select>
			</div>
			{once && (
				<div className="grid min-w-0 gap-2">
					<Label htmlFor="routine-date">Date</Label>
					<Input
						required
						id="routine-date"
						type="date"
						value={draft.run_date ?? ""}
						onChange={(event) =>
							onChange({ ...draft, run_date: event.target.value })
						}
					/>
				</div>
			)}
			<div className="grid min-w-0 gap-2 sm:min-w-36">
				<Label htmlFor="routine-time">
					{hourly ? "Minute of Hour" : "Time"}
				</Label>
				{hourly ? (
					<Select
						value={draft.local_time}
						onValueChange={(local_time) =>
							onChange({ ...draft, local_time })
						}
					>
						<SelectTrigger id="routine-time" className="w-full">
							<SelectValue />
						</SelectTrigger>
						<SelectContent className="max-h-60" position="popper">
							{Array.from({ length: 60 }, (_, i) => {
								const minute = String(i).padStart(2, "0");
								return (
									<SelectItem
										key={minute}
										value={"00:" + minute}
									>
										:{minute}
									</SelectItem>
								);
							})}
						</SelectContent>
					</Select>
				) : (
					<Input
						type="time"
						id="routine-time"
						required
						value={draft.local_time}
						onChange={(event) =>
							onChange({
								...draft,
								local_time: event.target.value,
							})
						}
					/>
				)}
			</div>
		</div>
	);
}

export function RoutinesLibrary({
	onOpenChat,
}: {
	onOpenChat: (id: string) => void;
}) {
	const client = useQueryClient();
	const list = $api.useQuery("get", "/api/chat/routines", {});
	const [draft, setDraft] = useState<Definition | null>(null);
	const [editing, setEditing] = useState<string | null>(null);
	const [removing, setRemoving] = useState<string | null>(null);
	const [error, setError] = useState("");
	const agentQuery = useAgents(undefined, { discoveryOnly: true });
	const agents =
		agentQuery.data?.filter((agent) => agent.channels.includes("chat")) ??
		[];
	const agentName = (id: string) =>
		agents.find((agent) => agent.id === id)?.name ?? "Unavailable Agent";
	const create = $api.useMutation("post", "/api/chat/routines");
	const edit = $api.useMutation("put", "/api/chat/routines/{routine_id}");
	const pause = $api.useMutation(
		"post",
		"/api/chat/routines/{routine_id}/pause",
	);
	const resume = $api.useMutation(
		"post",
		"/api/chat/routines/{routine_id}/resume",
	);
	const remove = $api.useMutation(
		"delete",
		"/api/chat/routines/{routine_id}",
	);
	const busy = [create, edit, pause, resume, remove].some(
		(action) => action.isPending,
	);
	const data = list.data;
	function reset() {
		setDraft(null);
		setEditing(null);
		setRemoving(null);
		setError("");
	}
	async function save(action: () => Promise<unknown>) {
		setError("");
		try {
			await action();
			reset();
			void client.invalidateQueries({
				queryKey: ["get", "/api/chat/conversations"],
			});
		} catch (err) {
			setError(
				err &&
					typeof err === "object" &&
					"detail" in err &&
					typeof err.detail === "string"
					? err.detail
					: "Couldn’t save this change. Check your access and try again.",
			);
		} finally {
			void list.refetch();
		}
	}
	const savedCount =
		data?.routines.filter((row) => !row.ended_at).length ?? 0;
	const showCreate = data && data.can_schedule && savedCount < data.limit;
	return (
		<div className="min-h-0 overflow-y-auto">
			<section
				aria-label="Personal Routines"
				className="mx-auto grid w-full max-w-2xl gap-6 px-5 py-8 sm:py-12"
			>
				<header className="grid gap-1.5">
					<div className="flex items-center gap-2">
						{draft && (
							<Button
								size="icon-sm"
								variant="ghost"
								aria-label="Back to Routines"
								disabled={busy}
								onClick={reset}
							>
								<ArrowLeft />
							</Button>
						)}
						<h1 className="text-2xl font-semibold tracking-tight">
							{draft
								? editing
									? "Edit Routine"
									: "New Routine"
								: "Routines"}
						</h1>
					</div>
					<p className="text-sm text-muted-foreground">
						{draft
							? "Choose what runs in your private chat and when."
							: "Ask in Chat to schedule a routine, or create one here. Each runs as you in a private chat."}
					</p>
				</header>
				{error && (
					<p role="alert" className="text-sm text-destructive">
						{error}
					</p>
				)}
				{list.isError && (
					<p role="alert">
						Couldn’t load routines.{" "}
						<Button
							variant="link"
							onClick={() => void list.refetch()}
						>
							Try Again
						</Button>
					</p>
				)}
				{list.isLoading && <p role="status">Loading routines…</p>}
				{data && !data.can_schedule && (
					<p className="rounded-lg bg-muted p-3 text-sm">
						Scheduling is disabled for your account. You can still
						pause or remove routines.
					</p>
				)}
				{draft ? (
					<form
						className="grid gap-5"
						onSubmit={(event) => {
							event.preventDefault();
							if (
								busy ||
								!draft.name.trim() ||
								!draft.instructions.trim()
							)
								return;
							void save(() =>
								editing
									? edit.mutateAsync({
											params: {
												path: { routine_id: editing },
											},
											body: draft,
										})
									: create.mutateAsync({ body: draft }),
							);
						}}
					>
						<div className="grid gap-2">
							<Label htmlFor="routine-name">Name</Label>
							<Input
								id="routine-name"
								required
								maxLength={100}
								value={draft.name}
								placeholder="Friday Reflection"
								onChange={(e) =>
									setDraft({ ...draft, name: e.target.value })
								}
							/>
						</div>
						<div className="grid gap-2">
							<Label htmlFor="routine-instructions">
								Instructions
							</Label>
							<Textarea
								id="routine-instructions"
								required
								maxLength={4000}
								className="min-h-28"
								value={draft.instructions}
								placeholder="Ask me to reflect on one decision I made this week. Use my past replies to suggest a follow-up question."
								onChange={(e) =>
									setDraft({
										...draft,
										instructions: e.target.value,
									})
								}
							/>
						</div>
						<div className="grid gap-2">
							<Label htmlFor="routine-agent">Agent</Label>
							<Select
								disabled={!!editing || agentQuery.isLoading}
								value={
									draft.agent_id ??
									(data?.can_use_default === false
										? ""
										: "default")
								}
								onValueChange={(value) =>
									setDraft({
										...draft,
										agent_id:
											value === "default" ? null : value,
									})
								}
							>
								<SelectTrigger
									id="routine-agent"
									className="w-full"
								>
									<SelectValue placeholder="Choose an Agent">
										{draft.agent_id
											? agentName(draft.agent_id)
											: data?.can_use_default === false
												? undefined
												: "Default Chat"}
									</SelectValue>
								</SelectTrigger>
								<SelectContent>
									{data?.can_use_default !== false && (
										<SelectItem value="default">
											Default Chat
										</SelectItem>
									)}
									{agents.map((agent) => (
										<SelectItem
											key={agent.id}
											value={agent.id}
										>
											{agent.name}
										</SelectItem>
									))}
								</SelectContent>
							</Select>
							<p className="text-xs text-muted-foreground">
								{agentQuery.isError
									? "Couldn’t load agents."
									: draft.agent_id
										? "This agent can use its tools and your connections as you, even when you’re offline."
										: "Choose an agent to use its tools and your connections."}
							</p>
						</div>
						<ScheduleFields draft={draft} onChange={setDraft} />
						<div className="flex flex-wrap items-center justify-between gap-3 border-t pt-4">
							<span className="flex items-center gap-1.5 text-xs text-muted-foreground">
								<CalendarClock className="size-4" />
								{draft.timezone.replaceAll("_", " ")}
							</span>
							<Button
								size="sm"
								type="submit"
								disabled={
									busy ||
									!data?.can_schedule ||
									(data?.can_use_default === false &&
										!draft.agent_id) ||
									!draft.name.trim() ||
									!draft.instructions.trim()
								}
							>
								{busy
									? "Saving…"
									: editing
										? "Save Changes"
										: "Schedule Routine"}
							</Button>
						</div>
					</form>
				) : (
					data && (
						<>
							{data.routines.length === 0 &&
								data.can_schedule && (
									<div className="rounded-xl border bg-gradient-to-br from-primary/5 to-transparent p-5">
										<Sunrise
											className="mb-3 size-7 text-primary"
											strokeWidth={1.5}
										/>
										<h3 className="font-medium">
											Make Time for a Weekly Review
										</h3>
										<p className="mt-1 text-sm text-muted-foreground">
											Have Chat ask what went well each
											Friday and follow up on last week’s
											goals.
										</p>
										<Button
											className="mt-3"
											size="sm"
											variant="outline"
											onClick={() =>
												setDraft({
													...newRoutine(),
													name: "Friday Reflection",
													instructions:
														"Ask me what went well this week and follow up on any goals I shared last Friday.",
													cadence: "friday",
													local_time: "15:00",
												})
											}
										>
											Use This Example
										</Button>
									</div>
								)}
							{data.routines.length > 0 && (
								<div className="divide-y">
									{data.routines.map((row) => {
										const params = {
											path: { routine_id: row.id },
										};
										const hour = Number(
											row.local_time.slice(0, 2),
										);
										const Icon =
											row.cadence === "hourly"
												? Clock3
												: row.cadence === "once"
													? CalendarClock
													: hour < 6 || hour >= 18
														? Moon
														: hour < 11
															? Sunrise
															: Sun;
										return (
											<section
												key={row.id}
												className="py-4 first:pt-0 last:pb-0"
											>
												<div className="flex items-start gap-3">
													<div className="grid size-10 shrink-0 place-items-center rounded-xl bg-primary/10 text-primary">
														<Icon
															className="size-5"
															strokeWidth={1.6}
														/>
													</div>
													<div className="min-w-0 flex-1">
														<button
															type="button"
															className="group flex max-w-full items-center gap-1 text-left text-sm font-semibold hover:underline"
															onClick={() =>
																onOpenChat(
																	row.conversation_id,
																)
															}
														>
															<span className="truncate">
																{row.name}
															</span>
															<ArrowUpRight className="size-3.5 shrink-0 text-muted-foreground" />
														</button>
														<p className="mt-0.5 text-xs text-muted-foreground">
															{row.agent_id && (
																<>
																	{agentName(
																		row.agent_id,
																	)}{" "}
																	·{" "}
																</>
															)}
															{scheduleLabel(row)}
														</p>
													</div>
												</div>
												{removing === row.id ? (
													<div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
														Remove this routine? The
														chat will stay.
														<Button
															variant="ghost"
															size="sm"
															disabled={busy}
															onClick={reset}
														>
															Cancel
														</Button>
														<Button
															variant="destructive"
															size="sm"
															disabled={busy}
															onClick={() =>
																void save(() =>
																	remove.mutateAsync(
																		{
																			params,
																		},
																	),
																)
															}
														>
															Remove
														</Button>
													</div>
												) : (
													<div className="mt-2 flex flex-wrap items-center gap-1 sm:ml-13">
														<span className="mr-auto text-xs text-muted-foreground">
															{runLabel(row)}
														</span>
														{!row.ended_at && (
															<>
																<Button
																	variant="ghost"
																	size="sm"
																	disabled={
																		busy ||
																		(!row.next_run_at &&
																			!data.can_schedule)
																	}
																	onClick={() =>
																		void save(
																			() =>
																				row.next_run_at
																					? pause.mutateAsync(
																							{
																								params,
																							},
																						)
																					: resume.mutateAsync(
																							{
																								params,
																							},
																						),
																		)
																	}
																>
																	{row.next_run_at ? (
																		<>
																			<Pause />
																			Pause
																		</>
																	) : (
																		<>
																			<Play />
																			Resume
																		</>
																	)}
																</Button>
																<Button
																	size="icon-sm"
																	variant="ghost"
																	aria-label={`Edit ${row.name}`}
																	disabled={
																		busy ||
																		!data.can_schedule
																	}
																	onClick={() => {
																		reset();
																		setEditing(
																			row.id,
																		);
																		setDraft(
																			{
																				agent_id:
																					row.agent_id,
																				run_date:
																					row.run_date,
																				name: row.name,
																				instructions:
																					row.instructions,
																				timezone:
																					row.timezone,
																				local_time:
																					row.local_time,
																				cadence:
																					row.cadence,
																			},
																		);
																	}}
																>
																	<Pencil />
																</Button>
															</>
														)}
														<Button
															size="icon-sm"
															variant="ghost"
															aria-label={`Remove ${row.name}`}
															disabled={busy}
															onClick={() =>
																setRemoving(
																	row.id,
																)
															}
														>
															<Trash2 />
														</Button>
													</div>
												)}
											</section>
										);
									})}
								</div>
							)}
							<div className="flex flex-wrap items-center justify-between gap-3 border-t pt-4">
								<span className="flex items-center gap-1.5 text-xs text-muted-foreground">
									<LockKeyhole className="size-3.5" />
									{savedCount} of {data.limit} personal
									routines
								</span>
								{showCreate && (
									<Button
										size="sm"
										disabled={busy}
										onClick={() => {
											reset();
											setDraft(newRoutine());
										}}
									>
										<Plus />
										New Routine
									</Button>
								)}
							</div>
						</>
					)
				)}
			</section>
		</div>
	);
}
