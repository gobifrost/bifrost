import { useEffect, useId, useState } from "react";
import { GitBranch, Tag, Zap } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { getSolutionGitSources } from "@/services/solutions";
import { listGitHubRefs } from "@/services/githubGitApp";
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { GitHubResourceSelect } from "@/pages/settings/GitHubResourceSelect";

export function SolutionGitSourcePicker({
	organizationId,
	sourceId,
	repoUrl,
	onChange,
	onWebhookEnabledChange,
	disabled = false,
}: {
	organizationId: string | null | undefined;
	sourceId: string | null;
	repoUrl: string;
	onChange: (
		sourceId: string | null,
		repoUrl?: string,
		defaultBranch?: string,
		webhookEnabled?: boolean,
	) => void;
	onWebhookEnabledChange?: (enabled: boolean) => void;
	disabled?: boolean;
}) {
	const id = useId();
	const sources = useQuery({
		queryKey: [
			"solution-git-sources",
			organizationId === undefined
				? "HOME"
				: (organizationId ?? "GLOBAL"),
		],
		queryFn: () => getSolutionGitSources(organizationId),
	});
	const connections = (sources.data?.sources ?? []).filter(
		(source) => source.enabled,
	);
	const selectedSource = connections.find((source) => source.id === sourceId);
	useEffect(() => {
		onWebhookEnabledChange?.(selectedSource?.webhook_enabled ?? false);
	}, [onWebhookEnabledChange, selectedSource?.webhook_enabled]);
	const selectedRepository = selectedSource?.repositories.find(
		(repo) =>
			`https://github.com/${repo.full_name}`.toLowerCase() ===
			repoUrl
				.replace(/\.git\/?$/, "")
				.replace(/\/$/, "")
				.toLowerCase(),
	);
	const unavailable =
		sourceId !== null && repoUrl.trim() !== "" && !selectedRepository;
	const setupHref =
		organizationId === undefined
			? "/settings/github?setup=solution"
			: `/settings/github?setup=solution&scope=${encodeURIComponent(organizationId ?? "global")}`;
	return (
		<div className="space-y-3">
			<div className="space-y-1.5">
				<Label htmlFor={id}>Connection</Label>
				<GitHubResourceSelect
					id={id}
					value={
						selectedSource?.id ??
						(sourceId !== null ? "" : "public")
					}
					placeholder="Choose public or a connection"
					disabled={disabled}
					loading={sources.isLoading}
					options={[
						{ value: "public", label: "Public Repository" },
						...connections.map((source) => ({
							value: source.id,
							label: source.name ?? source.app_name,
							detail: `${source.repositories.length} authorized ${source.repositories.length === 1 ? "repository" : "repositories"}`,
						})),
					]}
					onChange={(value) => {
						if (value === "public") onChange(null, "");
						else {
							onChange(value, "");
						}
					}}
				/>
			</div>
			{selectedSource && (
				<div className="space-y-1.5">
					<Label htmlFor={`${id}-repository`}>Repository</Label>
					<GitHubResourceSelect
						id={`${id}-repository`}
						disabled={disabled}
						value={
							selectedRepository
								? String(selectedRepository.id)
								: ""
						}
						placeholder="Choose an authorized repository"
						options={selectedSource.repositories.map(
							(repository) => ({
								value: String(repository.id),
								label: repository.full_name,
								detail: repository.private
									? "Private"
									: "Public",
							}),
						)}
						onChange={(value) => {
							const repository = selectedSource.repositories.find(
								(repo) => String(repo.id) === value,
							);
							if (repository)
								onChange(
									selectedSource.id,
									`https://github.com/${repository.full_name}`,
									repository.default_branch,
								);
						}}
					/>
				</div>
			)}
			{unavailable && (
				<p role="alert" className="text-sm text-destructive">
					The selected GitHub connection is unavailable for this scope
					or repository. Select an authorized connection before
					fetching.
				</p>
			)}
			{sources.error && (
				<p role="alert" className="text-sm text-destructive">
					{sources.error.message}
				</p>
			)}
			{!selectedSource && (
				<p className="text-xs text-muted-foreground">
					<a
						className="font-medium text-primary hover:underline"
						href={setupHref}
					>
						Set up a GitHub connection
					</a>{" "}
					to use a private repository.
				</p>
			)}
		</div>
	);
}

export function PrivateSolutionRepositoryFields({
	repoUrl,
	subpath,
	gitRef,
	gitTracking,
	gitAutoDeploy,
	webhookEnabled,
	legacyRef = false,
	organizationId = null,
	sourceId = null,
	onSubpathChange,
	onRefChange,
	onTrackingChange,
	onAutoDeployChange,
	onDisconnect,
}: {
	repoUrl: string;
	subpath: string;
	gitRef: string;
	gitTracking: "ref" | "branch" | "latest_release";
	gitAutoDeploy: "off" | "webhook" | "15m" | "hourly" | "6h" | "daily";
	webhookEnabled: boolean;
	legacyRef?: boolean;
	organizationId?: string | null;
	sourceId?: string | null;
	onSubpathChange: (value: string) => void;
	onRefChange: (value: string) => void;
	onTrackingChange: (value: "ref" | "branch" | "latest_release") => void;
	onAutoDeployChange: (
		value: "off" | "webhook" | "15m" | "hourly" | "6h" | "daily",
	) => void;
	onDisconnect: () => void;
}) {
	const id = useId();
	return (
		<div className="space-y-2 rounded-md border p-3">
			<Label htmlFor={`${id}-path`}>Subfolder</Label>
			<Input
				id={`${id}-path`}
				value={subpath}
				onChange={(event) => onSubpathChange(event.target.value)}
			/>
			<SolutionGitReferencePicker
				repoUrl={repoUrl}
				organizationId={organizationId}
				sourceId={sourceId}
				gitRef={gitRef}
				gitTracking={gitTracking}
				gitAutoDeploy={gitAutoDeploy}
				webhookEnabled={webhookEnabled}
				legacyRef={legacyRef}
				inputTestId="git-repo-ref"
				onChange={onRefChange}
				onTrackingChange={onTrackingChange}
				onAutoDeployChange={onAutoDeployChange}
			/>
			<Button type="button" variant="outline" onClick={onDisconnect}>
				Disconnect Git
			</Button>
		</div>
	);
}

/**
 * Select a branch, tag, or release from the exact repository and credentials
 * that will be used for the install. The text field remains available for a
 * named ref that is not in the fetched list; commit SHAs are not supported by
 * the repository clone path and intentionally are not offered as a choice.
 */
export function SolutionGitReferencePicker({
	repoUrl,
	organizationId,
	sourceId,
	gitRef,
	gitTracking,
	gitAutoDeploy,
	webhookEnabled = false,
	legacyRef = false,
	onChange,
	onTrackingChange,
	onAutoDeployChange,
	inputTestId,
	disabled = false,
}: {
	repoUrl: string;
	organizationId: string | null | undefined;
	sourceId: string | null;
	gitRef: string;
	gitTracking: "ref" | "branch" | "latest_release";
	gitAutoDeploy: "off" | "webhook" | "15m" | "hourly" | "6h" | "daily";
	webhookEnabled?: boolean;
	legacyRef?: boolean;
	onChange: (ref: string) => void;
	onTrackingChange: (value: "ref" | "branch" | "latest_release") => void;
	onAutoDeployChange: (
		value: "off" | "webhook" | "15m" | "hourly" | "6h" | "daily",
	) => void;
	inputTestId?: string;
	disabled?: boolean;
}) {
	const id = useId();
	const refId = `${id}-explicit`;
	const normalizedRepoUrl = repoUrl.trim();
	const [manual, setManual] = useState(gitRef !== "");
	const canLoadReferences = (() => {
		try {
			const url = new URL(normalizedRepoUrl);
			return (
				url.protocol === "https:" &&
				url.hostname === "github.com" &&
				url.pathname.split("/").filter(Boolean).length === 2
			);
		} catch {
			return false;
		}
	})();
	const references = useQuery({
		queryKey: [
			"solution-git-references",
			normalizedRepoUrl,
			sourceId,
			organizationId,
		],
		queryFn: () =>
			listGitHubRefs(
				normalizedRepoUrl,
				organizationId,
				sourceId ?? undefined,
			),
		enabled: gitTracking === "latest_release" && canLoadReferences,
	});
	const branchChoices = (references.data?.branches ?? []).map(
		(reference) => ({
			label: `Branch: ${reference.name}`,
			value: reference.value,
		}),
	);
	const branchValues = new Set(branchChoices.map((choice) => choice.value));
	const releaseChoices = (references.data?.releases ?? [])
		.filter((reference) => !reference.draft)
		.filter((reference) => !reference.prerelease)
		.filter((reference) => !branchValues.has(reference.value))
		.map((reference) => ({
			label: `Release: ${reference.name || reference.tag_name}`,
			value: reference.value,
			detail: `Tag: ${reference.tag_name ?? reference.value}`,
		}));
	const releaseValues = new Set(
		(references.data?.releases ?? []).map((reference) => reference.value),
	);
	const latestTag = references.data?.latest_release;

	const pinnedChoices = [
		...releaseChoices,
		...(references.data?.tags ?? [])
			.filter(
				(reference) =>
					!branchValues.has(reference.value) &&
					!releaseValues.has(reference.value),
			)
			.map((reference) => ({
				label: `Tag: ${reference.name}`,
				value: reference.value,
			})),
	];
	const hasPinnedChoice = pinnedChoices.some(
		(choice) => choice.value === gitRef,
	);
	const showPinnedManual =
		gitRef === "" || manual || (gitRef !== "" && !hasPinnedChoice);

	return (
		<div className="space-y-3 rounded-md border border-primary/25 bg-primary/5 p-3">
			<div className="space-y-1.5">
				<Label htmlFor={id}>
					{gitTracking === "branch" ? (
						<GitBranch
							aria-hidden="true"
							className="size-4 text-primary"
						/>
					) : (
						<Tag
							aria-hidden="true"
							className="size-4 text-primary"
						/>
					)}
					Deploy From
				</Label>
				<GitHubResourceSelect
					id={id}
					placeholder="Select Source"
					value={gitTracking}
					disabled={disabled}
					options={[
						{ value: "branch", label: "Branch" },
						{
							value: "latest_release",
							label: `Latest Stable Release${latestTag ? ` (${latestTag})` : ""}`,
						},
						{
							value: "ref",
							label:
								legacyRef && gitTracking === "ref"
									? "Saved Reference"
									: "Specific Release or Tag",
						},
					]}
					onOpenChange={(open) => {
						if (
							open &&
							canLoadReferences &&
							!references.data &&
							!references.isFetching
						)
							void references.refetch();
					}}
					onChange={(value) => {
						const tracking = value as
							"ref" | "branch" | "latest_release";
						onTrackingChange(tracking);
						setManual(false);
						onChange("");
						if (tracking === "ref") onAutoDeployChange("off");
					}}
				/>
			</div>
			{gitTracking === "latest_release" &&
				references.data &&
				!latestTag && (
					<p role="alert" className="text-sm text-destructive">
						No stable release is available. Choose a branch or
						publish a stable release on GitHub.
					</p>
				)}
			{gitTracking === "branch" && (
				<div className="space-y-1.5">
					<Label htmlFor={`${id}-branch`}>Branch</Label>
					<GitHubResourceSelect
						id={`${id}-branch`}
						value={gitRef || "__bifrost_default_branch__"}
						placeholder="Repository Default Branch"
						disabled={disabled}
						options={[
							{
								value: "__bifrost_default_branch__",
								label: "Repository Default Branch",
							},
							...branchChoices,
							...(gitRef && !branchValues.has(gitRef)
								? [
										{
											value: gitRef,
											label: "Branch: " + gitRef,
										},
									]
								: []),
						]}
						onOpenChange={(open) => {
							if (
								open &&
								canLoadReferences &&
								!references.data &&
								!references.isFetching
							)
								void references.refetch();
						}}
						onChange={(value) =>
							onChange(
								value === "__bifrost_default_branch__"
									? ""
									: value,
							)
						}
					/>
				</div>
			)}
			{gitTracking === "ref" && (
				<div className="space-y-1.5">
					<Label htmlFor={refId}>
						{legacyRef
							? "Existing Reference (Can Be a Branch)"
							: "Release or Tag"}
					</Label>
					<GitHubResourceSelect
						id={refId}
						value={
							showPinnedManual
								? "__bifrost_manual_ref__"
								: gitRef || "__bifrost_manual_ref__"
						}
						placeholder="Choose a release or tag"
						disabled={disabled}
						options={[
							{
								value: "__bifrost_manual_ref__",
								label: "Enter a Reference Manually",
							},
							...pinnedChoices,
						]}
						onOpenChange={(open) => {
							if (
								open &&
								canLoadReferences &&
								!references.data &&
								!references.isFetching
							)
								void references.refetch();
						}}
						onChange={(value) => {
							if (value === "__bifrost_manual_ref__") {
								setManual(true);
								return;
							}
							setManual(false);
							onChange(value);
						}}
					/>
					{showPinnedManual && (
						<Input
							aria-label="Git Reference"
							id={`${refId}-manual`}
							data-testid={inputTestId}
							value={gitRef}
							placeholder="v1.2.3"
							disabled={disabled}
							onChange={(event) => onChange(event.target.value)}
						/>
					)}
				</div>
			)}
			{gitTracking !== "ref" && (
				<div className="space-y-3 border-t border-primary/20 pt-3">
					<div className="flex items-center justify-between gap-3">
						<div className="space-y-0.5">
							<Label htmlFor={`${id}-auto-deploy`}>
								<Zap
									aria-hidden="true"
									className="size-4 text-primary"
								/>
								Automatic Deployments
							</Label>
							<p className="text-xs text-muted-foreground">
								{gitTracking === "latest_release"
									? "Deploy new stable releases. Drafts and prereleases are skipped."
									: "Deploy new commits pushed to this branch."}
							</p>
						</div>
						<Switch
							id={`${id}-auto-deploy`}
							checked={gitAutoDeploy !== "off"}
							disabled={disabled}
							onCheckedChange={(enabled) =>
								onAutoDeployChange(
									enabled
										? webhookEnabled
											? "webhook"
											: "15m"
										: "off",
								)
							}
						/>
					</div>
					{gitAutoDeploy !== "off" && (
						<div className="space-y-1.5">
							<Label htmlFor={`${id}-frequency`}>
								Update Frequency
							</Label>
							<GitHubResourceSelect
								id={`${id}-frequency`}
								placeholder="Select Frequency"
								value={gitAutoDeploy}
								disabled={disabled}
								options={[
									...(webhookEnabled
										? [
												{
													value: "webhook",
													label: "Immediately (Webhook)",
												},
											]
										: []),
									{
										value: "15m",
										label: "Every 15 Minutes",
									},
									{ value: "hourly", label: "Hourly" },
									{ value: "6h", label: "Every 6 Hours" },
									{ value: "daily", label: "Daily" },
								]}
								onChange={(value) =>
									onAutoDeployChange(
										value as
											| "webhook"
											| "15m"
											| "hourly"
											| "6h"
											| "daily",
									)
								}
							/>
						</div>
					)}
				</div>
			)}
			{references.isError && (
				<p role="alert" className="text-sm text-destructive">
					{references.error.message}
				</p>
			)}
		</div>
	);
}
