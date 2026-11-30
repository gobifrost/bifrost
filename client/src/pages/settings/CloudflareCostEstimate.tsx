import { ExternalLink } from "lucide-react";

// Public Workers Paid overage rates for Cloudflare Containers, verified 2026-11-28.
const PRICING_URL = "https://developers.cloudflare.com/containers/platform/pricing/";
const BILLING_URL = "https://dash.cloudflare.com/?to=/:account/billing";
const STANDARD_WORKER = { vcpu: 1, memoryGiB: 4, diskGB: 8 };
const STANDARD_MEMORY_BYTES = STANDARD_WORKER.memoryGiB * 1024 ** 3;
const USD_PER_RESOURCE_SECOND = { vcpu: 0.000020, memoryGiB: 0.0000025, diskGB: 0.00000007 };
const HOURS_PER_MONTH = 730;
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

const hourlyUsd = new Intl.NumberFormat("en-US", {
	style: "currency", currency: "USD", minimumFractionDigits: 3, maximumFractionDigits: 3,
});

function costRange(hours: number, workers: number, format = usd): string {
	const seconds = hours * 3600 * workers;
	const memoryAndDisk = (
		STANDARD_WORKER.memoryGiB * USD_PER_RESOURCE_SECOND.memoryGiB
		+ STANDARD_WORKER.diskGB * USD_PER_RESOURCE_SECOND.diskGB
	) * seconds;
	const maxCpu = STANDARD_WORKER.vcpu * USD_PER_RESOURCE_SECOND.vcpu * seconds;
	return `${format.format(memoryAndDisk)}–${format.format(memoryAndDisk + maxCpu)}`;
}

export function CloudflareCostEstimate({
	maxWorkers,
	memoryLimitBytes,
}: {
	maxWorkers: number | null;
	memoryLimitBytes?: number | null;
}) {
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
					<dl className="grid gap-4 sm:grid-cols-2" aria-live="polite">
						<div>
							<dt className="text-sm text-muted-foreground">One Worker While Running</dt>
							<dd className="text-lg font-semibold tabular-nums">{costRange(1, 1, hourlyUsd)} / hour</dd>
						</div>
						<div>
							<dt className="text-sm text-muted-foreground">One Worker Running 24/7</dt>
							<dd className="text-lg font-semibold tabular-nums">{costRange(HOURS_PER_MONTH, 1)} / month</dd>
						</div>
						{maxWorkers !== null && maxWorkers > 1 && (
							<div>
								<dt className="text-sm text-muted-foreground">{maxWorkers} Workers Running 24/7</dt>
								<dd className="text-lg font-semibold tabular-nums">{costRange(HOURS_PER_MONTH, maxWorkers)} / month</dd>
							</div>
						)}
					</dl>
					<p className="text-sm text-muted-foreground">
						Cloudflare bills while a worker is running, including warm idle time. Billing stops when it sleeps.
					</p>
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
				<a className="inline-flex items-center gap-1.5 text-primary underline underline-offset-4" href={PRICING_URL} target="_blank" rel="noreferrer" aria-label="View Cloudflare Pricing (opens in a new tab)">
					View Cloudflare Pricing <ExternalLink aria-hidden="true" className="size-3.5" />
				</a>
				<a className="inline-flex items-center gap-1.5 text-primary underline underline-offset-4" href={BILLING_URL} target="_blank" rel="noreferrer" aria-label="Open Cloudflare Billing (opens in a new tab)">
					Open Cloudflare Billing <ExternalLink aria-hidden="true" className="size-3.5" />
				</a>
			</div>
		</section>
	);
}
