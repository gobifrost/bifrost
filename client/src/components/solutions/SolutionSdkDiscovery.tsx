import { useState } from "react";
import { Code2, Copy, LockKeyhole, PackageOpen } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
	CardTitle,
} from "@/components/ui/card";
import type { components } from "@/lib/v1";

type Solution = components["schemas"]["Solution"];
type SdkExports = NonNullable<Solution["sdk_exports"]>;
type SdkMetadata = {
	signature?: string;
	description?: string;
	sensitive?: string[];
};

type Props = Pick<
	Solution,
	"module_name" | "sdk_exports" | "allow_sdk_access"
> & {
	solutionId: string;
	solutionSlug: string;
};

function parseMetadata(value: unknown): SdkMetadata {
	if (!value || typeof value !== "object") return {};
	const fields = value as Record<string, unknown>;
	return {
		signature:
			typeof fields.signature === "string" ? fields.signature : undefined,
		description:
			typeof fields.description === "string"
				? fields.description
				: undefined,
		sensitive: Array.isArray(fields.sensitive)
			? fields.sensitive.filter(
					(item): item is string => typeof item === "string",
				)
			: undefined,
	};
}

function exportEntries(sdkExports: SdkExports) {
	return Object.entries(sdkExports).flatMap(([namespace, functions]) =>
		Object.entries(functions).map(([name, value]) => ({
			namespace,
			name,
			metadata: parseMetadata(value),
		})),
	);
}

/** Read-only view of the deploy-discovered Python SDK available to workflows. */
export function SolutionSdkDiscovery({
	solutionId,
	solutionSlug,
	module_name: moduleName,
	sdk_exports: sdkExports,
	allow_sdk_access: allowSdkAccess,
}: Props) {
	const entries = exportEntries(sdkExports ?? {});
	const example = entries[0];
	const importPath = moduleName ? `solutions.${moduleName}` : null;
	const isPublished =
		allowSdkAccess && importPath !== null && entries.length > 0;

	return (
		<Card>
			<CardHeader>
				<div className="flex flex-wrap items-center justify-between gap-2">
					<div className="flex items-center gap-2">
						<PackageOpen className="size-5" />
						<CardTitle role="heading" aria-level={2}>
							Solution SDK
						</CardTitle>
					</div>
					{!allowSdkAccess ? (
						<Badge variant="outline">Disabled</Badge>
					) : isPublished ? (
						<Badge variant="secondary">
							Available to workflows
						</Badge>
					) : null}
				</div>
				<CardDescription>
					{moduleName
						? `Published as ${moduleName} for other workflows and Solutions.`
						: "This Solution does not publish a named SDK module."}
				</CardDescription>
			</CardHeader>
			<CardContent className="space-y-5">
				{!allowSdkAccess ? (
					<div className="flex gap-3 rounded-md border border-warning/40 bg-warning/10 p-3 text-sm">
						<LockKeyhole className="mt-0.5 size-4 shrink-0 text-warning" />
						<div>
							<p className="font-medium">
								SDK access is disabled
							</p>
							<p className="mt-1 text-muted-foreground">
								Enable Allow SDK access in this Solution&apos;s
								settings to publish its SDK to other workflows.
							</p>
						</div>
					</div>
				) : !isPublished ? (
					<p className="text-sm text-muted-foreground">
						No public SDK exports were discovered for this Solution.
					</p>
				) : (
					<>
						<div className="space-y-3">
							{entries.map(({ namespace, name, metadata }) => (
								<div
									key={`${namespace}:${name}`}
									className="rounded-md border p-3"
								>
									<code className="rounded bg-muted px-1.5 py-0.5 text-xs font-medium">
										{namespace}.{name}
									</code>
									{metadata.signature && (
										<code className="mt-2 block overflow-x-auto text-xs text-muted-foreground">
											{metadata.signature}
										</code>
									)}
									{metadata.description && (
										<p className="mt-2 text-sm text-muted-foreground">
											{metadata.description}
										</p>
									)}
									{metadata.sensitive?.length ? (
										<p className="mt-2 text-xs text-muted-foreground">
											Sensitive fields:{" "}
											{metadata.sensitive.join(", ")}
										</p>
									) : null}
								</div>
							))}
						</div>
						{example && (
							<div className="grid gap-4 lg:grid-cols-2">
								<UsageSnippet
									label="Direct SDK usage"
									value={`from ${importPath} import ${example.namespace}\n\nawait ${example.namespace}.${example.name}(...)`}
								/>
								<UsageSnippet
									label="Bound SDK usage"
									value={`from bifrost import solutions\n\ndocs = await solutions.bind('${solutionSlug}', installation_id='${solutionId}')\nawait docs.${example.namespace}.${example.name}(...)`}
								/>
							</div>
						)}
					</>
				)}
			</CardContent>
		</Card>
	);
}

function UsageSnippet({ label, value }: { label: string; value: string }) {
	const [message, setMessage] = useState<string | null>(null);
	async function copy() {
		try {
			await navigator.clipboard.writeText(value);
			setMessage("Copied");
		} catch {
			setMessage("Select the code to copy it manually.");
		}
	}
	return (
		<div className="min-w-0 space-y-2">
			<p className="flex items-center gap-2 text-sm font-medium">
				<Code2 className="size-4" />
				{label}
			</p>
			<pre
				aria-label={label}
				className="overflow-x-auto rounded-sm bg-muted p-3 text-xs"
			>
				<code>{value}</code>
			</pre>
			<Button
				variant="ghost"
				className="min-h-11"
				onClick={() => void copy()}
			>
				<Copy className="size-4" />
				Copy {label.toLowerCase()}
			</Button>
			{message && (
				<p role="status" className="text-xs text-muted-foreground">
					{message}
				</p>
			)}
		</div>
	);
}
