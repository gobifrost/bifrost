import { useId } from "react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** Webhook rate-limit amounts. An empty maximum disables the limit. */
export function RateLimitFields({
	perMinute,
	onPerMinuteChange,
	windowSeconds,
	onWindowSecondsChange,
}: {
	perMinute: number | null;
	onPerMinuteChange: (value: number | null) => void;
	windowSeconds: number;
	onWindowSecondsChange: (value: number) => void;
}) {
	const id = useId();

	return (
		<>
			<div className="min-w-0 space-y-2">
				<Label htmlFor={`${id}-per-minute`}>Max events</Label>
				<Input
					className="min-h-11"
					id={`${id}-per-minute`}
					type="number"
					min={1}
					value={perMinute ?? ""}
					onChange={(e) =>
						onPerMinuteChange(
							e.target.value === ""
								? null
								: Number(e.target.value),
						)
					}
					placeholder="60 (leave empty to disable)"
				/>
				<p className="text-sm leading-6 text-muted-foreground [overflow-wrap:anywhere]">
					Maximum events accepted within the window below. Leave empty
					to disable the limit.
				</p>
			</div>

			<div className="min-w-0 space-y-2">
				<Label htmlFor={`${id}-window`}>Per (seconds)</Label>
				<Input
					className="min-h-11"
					id={`${id}-window`}
					type="number"
					min={1}
					value={windowSeconds}
					onChange={(e) =>
						onWindowSecondsChange(Number(e.target.value))
					}
				/>
				<p className="text-sm leading-6 text-muted-foreground [overflow-wrap:anywhere]">
					Window duration. Default 60 means the limit above applies
					per minute.
				</p>
			</div>
		</>
	);
}
