import { useState } from "react";

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

// Public Workers Paid overage rates for Cloudflare Containers, verified 2026-11-28.
const PRICING_URL = "https://developers.cloudflare.com/containers/platform/pricing/";
const BILLING_URL = "https://dash.cloudflare.com/?to=/:account/billing";
const STANDARD_WORKER = { vcpu: 1, memoryGiB: 4, diskGB: 8 };
const STANDARD_MEMORY_BYTES = STANDARD_WORKER.memoryGiB * 1024 ** 3;
const USD_PER_RESOURCE_SECOND = { vcpu: 0.000020, memoryGiB: 0.0000025, diskGB: 0.00000007 };
const HOURS_PER_MONTH = 730;
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

function costRange(hours: number, workers: number): string {
	const seconds = hours * 3600 * workers;
	const memoryAndDisk = (
		STANDARD_WORKER.memoryGiB * USD_PER_RESOURCE_SECOND.memoryGiB
		+ STANDARD_WORKER.diskGB * USD_PER_RESOURCE_SECOND.diskGB
	) * seconds;
	const maxCpu = STANDARD_WORKER.vcpu * USD_PER_RESOURCE_SECOND.vcpu * seconds;
	return hours === 0 ? usd.format(0) : `${usd.format(memoryAndDisk)}–${usd.format(memoryAndDisk + maxCpu)}`;
}

export function CloudflareCostEstimate({
	maxWorkers,
	memoryLimitBytes,
}: {
	maxWorkers: number | null;
	memoryLimitBytes?: number | null;
}) {
	const [hours, setHours] = useState(String(HOURS_PER_MONTH));
	const runningHours = Number(hours);
	const validHours = hours.trim() !== "" && Number.isInteger(runningHours)
		&& runningHours >= 0 && runningHours <= 744;
	const supported = memoryLimitBytes == null || memoryLimitBytes === STANDARD_MEMORY_BYTES;

	return (
		<section className="space-y-4 border-t pt-5" aria-labelledby="cloudflare-cost-heading">
			<div className="space-y-1">
				<h3 id="cloudflare-cost-heading" className="font-medium">Estimated Container Cost</h3>
				<p className="text-sm text-muted-foreground">
					New provider deployments · {STANDARD_WORKER.vcpu} vCPU · {STANDARD_WORKER.memoryGiB} GiB RAM · {STANDARD_WORKER.diskGB} GB disk
				</p>
			</div>
			{supported ? (
				<>
					<div className="space-y-2">
						<Label htmlFor="cloudflare-running-hours">Monthly Running Hours per Worker</Label>
						<Input
							id="cloudflare-running-hours"
							type="number"
							min={0}
							max={744}
							step={1}
							value={hours}
							aria-invalid={!validHours || undefined}
							aria-describedby="cloudflare-running-hours-help"
							onChange={(event) => setHours(event.target.value)}
							className="w-32"
						/>
						<p id="cloudflare-running-hours-help" className="text-sm text-muted-foreground">
							{validHours ? "Count warm idle time and time spent running jobs." : "Enter a whole number from 0 to 744."}
						</p>
					</div>
					{validHours && (
						<dl className="grid gap-4 sm:grid-cols-2" aria-live="polite">
							<div>
								<dt className="text-sm text-muted-foreground">One Worker</dt>
								<dd className="text-lg font-semibold tabular-nums">{costRange(runningHours, 1)} / month</dd>
							</div>
							{maxWorkers !== null && maxWorkers > 1 && (
								<div>
									<dt className="text-sm text-muted-foreground">{maxWorkers} Workers at This Limit</dt>
									<dd className="text-lg font-semibold tabular-nums">{costRange(runningHours, maxWorkers)} / month</dd>
								</div>
							)}
						</dl>
					)}
				</>
			) : (
				<p className="text-sm text-muted-foreground">
					This estimate is available for the standard 4 GiB profile.
				</p>
			)}
			<p className="text-sm text-muted-foreground">
				USD at published overage rates, from zero to full CPU use. Before included usage.
				The Workers plan, network traffic, Workers and Durable Objects charges, and logs are separate.
			</p>
			<div className="flex flex-wrap gap-x-4 gap-y-2 text-sm">
				<a className="text-primary underline underline-offset-4" href={PRICING_URL} target="_blank" rel="noreferrer">
					View Cloudflare Pricing
				</a>
				<a className="text-primary underline underline-offset-4" href={BILLING_URL} target="_blank" rel="noreferrer">
					Open Cloudflare Billing
				</a>
			</div>
		</section>
	);
}
