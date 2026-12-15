import { useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { getSolutionGitSources } from "@/services/solutions";
import { listGitHubRefs } from "@/services/githubGitApp";
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { GitHubResourceSelect } from "@/pages/settings/GitHubResourceSelect";

export function SolutionGitSourcePicker({
	organizationId,
	sourceId,
	repoUrl,
	onChange,
	disabled = false,
}: {
	organizationId: string | null | undefined;
	sourceId: string | null;
	repoUrl: string;
	onChange: (
		sourceId: string | null,
		repoUrl?: string,
		defaultBranch?: string,
	) => void;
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
						else onChange(value, "");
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
						className="underline hover:text-foreground"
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
	organizationId = null,
	sourceId = null,
	onSubpathChange,
	onRefChange,
	onDisconnect,
}: {
	repoUrl: string;
	subpath: string;
	gitRef: string;
	organizationId?: string | null;
	sourceId?: string | null;
	onSubpathChange: (value: string) => void;
	onRefChange: (value: string) => void;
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
				inputTestId="git-repo-ref"
				onChange={onRefChange}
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
	onChange,
	inputTestId,
	disabled = false,
}: {
	repoUrl: string;
	organizationId: string | null | undefined;
	sourceId: string | null;
	gitRef: string;
	onChange: (ref: string) => void;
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
		enabled: false,
	});
	const branchChoices = (references.data?.branches ?? []).map(
		(reference) => ({
			label: `Branch: ${reference.name}`,
			value: reference.value,
			detail: "Branch",
		}),
	);
	const branchValues = new Set(branchChoices.map((choice) => choice.value));
	const releaseChoices = (references.data?.releases ?? [])
		.filter((reference) => !reference.draft)
		.filter((reference) => !branchValues.has(reference.value))
		.map((reference) => ({
			label: `Release${reference.prerelease ? " (pre-release)" : ""}: ${reference.name || reference.tag_name}`,
			value: reference.value,
			detail: `Tag: ${reference.tag_name ?? reference.value}${reference.prerelease ? " (pre-release)" : ""}`,
		}));
	const releaseValues = new Set(releaseChoices.map((choice) => choice.value));
	const candidateChoices = [
		...branchChoices,
		...releaseChoices,
		...(references.data?.tags ?? [])
			.filter((reference) => !releaseValues.has(reference.value))
			.map((reference) => ({
				label: `Tag: ${reference.name}`,
				value: reference.value,
				detail: "Tag",
			})),
	];
	const seenReferenceValues = new Set<string>();
	const choices = candidateChoices.filter((choice) => {
		if (seenReferenceValues.has(choice.value)) return false;
		seenReferenceValues.add(choice.value);
		return true;
	});
	const hasSelectedChoice = choices.some((choice) => choice.value === gitRef);
	const showManual = manual || (gitRef !== "" && !hasSelectedChoice);
	const selectedValue = showManual
		? "__bifrost_manual_ref__"
		: gitRef || "__bifrost_default_ref__";

	return (
		<div className="space-y-1.5">
			<Label htmlFor={id}>Reference</Label>
			<GitHubResourceSelect
				id={id}
				value={selectedValue}
				placeholder="Use the default branch"
				disabled={disabled}
				options={[
					{
						value: "__bifrost_default_ref__",
						label: "Default Branch",
					},
					{
						value: "__bifrost_manual_ref__",
						label: "Enter a Reference Manually",
					},
					...choices,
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
					onChange(value === "__bifrost_default_ref__" ? "" : value);
				}}
			/>
			{showManual && (
				<>
					<Label htmlFor={refId} className="text-xs">
						Reference (branch, tag, or release)
					</Label>
					<Input
						id={refId}
						data-testid={inputTestId}
						value={gitRef}
						placeholder="main"
						disabled={disabled}
						onChange={(event) => onChange(event.target.value)}
					/>
				</>
			)}
			{references.isError && (
				<p role="alert" className="text-sm text-destructive">
					{references.error.message}
				</p>
			)}
			<p className="text-xs text-muted-foreground">
				Choose a listed branch, tag, or release, or enter its named ref.
				Commit SHAs are not supported.
			</p>
		</div>
	);
}
