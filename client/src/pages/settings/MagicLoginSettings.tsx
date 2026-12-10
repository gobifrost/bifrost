import { useId } from "react";
import { Button } from "@/components/ui/button";
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
	CardTitle,
} from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { useMagicLoginSettings } from "@/services/magic-login-settings";

export function MagicLoginSettings() {
	const id = useId();
	const { settings, save } = useMagicLoginSettings();
	const policy = settings.data;

	return (
		<Card>
			<CardHeader>
				<CardTitle>Magic Login Links</CardTitle>
				<CardDescription>
					Allow authorized users and workflows to issue one-time Bifrost sign-in links.
				</CardDescription>
			</CardHeader>
			<CardContent className="space-y-4">
				{settings.isPending && <p role="status">Loading settings…</p>}
				{settings.isError && (
					<div className="space-y-2">
						<p role="alert">Could not load magic login settings.</p>
						<Button variant="outline" onClick={() => void settings.refetch()}>
							Try Again
						</Button>
					</div>
				)}
				{policy && (
					<div className="flex items-start justify-between gap-4">
						<div className="min-w-0 space-y-1">
							<Label htmlFor={id}>
								Enable Magic Login Links
							</Label>
							<p id={`${id}-help`} className="text-sm text-muted-foreground">
								{policy.unavailable_reason ??
									"Turning this off blocks new links and stops unused links from being redeemed."}
							</p>
						</div>
						<Switch
							id={id}
							aria-describedby={`${id}-help`}
							checked={policy.enabled}
							disabled={
								settings.isError ||
								save.isPending ||
								(!policy.enabled && Boolean(policy.unavailable_reason))
							}
							onCheckedChange={(enabled) => save.mutate({ body: { enabled } })}
						/>
					</div>
				)}
				{save.isError && (
					<p role="alert" className="text-sm text-destructive">
						Could not save magic login settings. Try again.
					</p>
				)}
			</CardContent>
		</Card>
	);
}
