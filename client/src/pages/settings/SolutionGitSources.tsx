import { GitFork, Plug, Plus } from "lucide-react";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@/contexts/AuthContext";
import { OrganizationSelect } from "@/components/forms/OrganizationSelect";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { GitHubCredentialRemoval } from "./GitHubCredentialRemoval";
import { GitHubAppSetup } from "./GitHubAppSetup";
import {
	disconnectSolutionGitSource,
	listSolutionGitSources,
	removeSolutionGitSource,
	reuseSolutionGitApp,
	type GitAppSetup,
} from "@/services/githubGitApp";

export function SolutionGitSources({
	onPurposeDetected,
	callbackSetup,
}: {
	onPurposeDetected: (
		purpose: "workspace" | "solution",
		setup: GitAppSetup,
	) => void;
	callbackSetup?: GitAppSetup;
}) {
	const { user } = useAuth();
	const [scope, setScope] = useState<string | null>(
		callbackSetup
			? (callbackSetup.source_organization_id ?? null)
			: (user?.organizationId ?? null),
	);
	const [initialSetup, setInitialSetup] = useState<
		GitAppSetup | null | undefined
	>(callbackSetup);
	const [attempt, setAttempt] = useState(0);
	const [error, setError] = useState<string | null>(null);
	const [pending, setPending] = useState(false);
	const [confirmingRemove, setConfirmingRemove] = useState<string | null>(
		null,
	);
	const sources = useQuery({
		queryKey: ["solution-github-sources", scope],
		queryFn: () => listSolutionGitSources(scope),
	});

	async function perform(action: () => Promise<void>) {
		setError(null);
		setPending(true);
		try {
			await action();
		} catch (caught) {
			setError(
				caught instanceof Error
					? caught.message
					: "Source setup failed.",
			);
		} finally {
			setPending(false);
		}
	}

	async function reuse(sourceId?: string) {
		const setup = await reuseSolutionGitApp(scope, sourceId);
		setInitialSetup(setup);
		setAttempt((value) => value + 1);
	}

	async function remove(sourceId: string) {
		await removeSolutionGitSource(sourceId, scope);
		setConfirmingRemove(null);
		await sources.refetch();
	}

	return (
		<section
			aria-label="Solution GitHub Sources"
			className="@container space-y-5"
		>
			<div>
				<h3 className="text-base font-semibold">
					Solution Repository Sources
				</h3>
				<p className="text-sm text-muted-foreground">
					Authorize private repositories for this scope. Each Solution
					chooses its own repository and ref.
				</p>
			</div>
			<div className="flex flex-wrap items-center gap-3">
				<div className="w-full @lg:w-64">
					<OrganizationSelect
						aria-label="Source Organization"
						value={scope}
						onChange={(value) => {
							setScope(value ?? null);
							setInitialSetup(null);
							setConfirmingRemove(null);
							setAttempt((current) => current + 1);
						}}
						disabled={pending}
						showGlobal
					/>
				</div>
				<Button
					variant="outline"
					disabled={pending}
					onClick={() => void perform(() => reuse())}
				>
					Use Workspace App Registration
				</Button>
			</div>
			{((error && !confirmingRemove) || sources.error) && (
				<p role="alert" className="text-sm text-destructive">
					{error ?? sources.error?.message}
				</p>
			)}
			<div className="max-h-72 divide-y overflow-auto rounded-lg border bg-card empty:hidden">
				{sources.data?.sources.map((source) => (
					<div
						key={source.id}
						className="flex flex-wrap items-start justify-between gap-3 p-4"
					>
						<div className="flex min-w-0 items-start gap-3">
							<GitFork
								className="mt-0.5 size-5 shrink-0 text-primary"
								aria-hidden="true"
							/>
							<div className="min-w-0">
								<div className="flex flex-wrap items-center gap-2">
									<p className="[overflow-wrap:anywhere] font-medium">
										{source.app_name}
									</p>
									<Badge
										variant={
											source.enabled
												? "success"
												: "secondary"
										}
									>
										{source.enabled
											? "Connected"
											: "Disconnected"}
									</Badge>
								</div>
								<ul className="mt-1 [overflow-wrap:anywhere] text-sm text-muted-foreground">
									{source.repositories.map((repo) => (
										<li key={repo.id}>{repo.full_name}</li>
									))}
								</ul>
							</div>
						</div>
						<div className="flex flex-wrap items-center gap-1">
							<Button
								variant="outline"
								disabled={pending}
								onClick={() =>
									void perform(() => reuse(source.id))
								}
							>
								{source.enabled ? (
									<Plus aria-hidden="true" />
								) : (
									<Plug aria-hidden="true" />
								)}
								{source.enabled
									? "Add Repository"
									: "Reconnect Source"}
							</Button>
							{source.enabled && (
								<Button
									variant="outline"
									disabled={pending}
									onClick={() =>
										void perform(async () => {
											await disconnectSolutionGitSource(
												source.id,
												scope,
											);
											await sources.refetch();
										})
									}
								>
									Disconnect Source
								</Button>
							)}
							{!source.enabled && (
								<GitHubCredentialRemoval
									appName={source.app_name}
									target="source"
									open={confirmingRemove === source.id}
									pending={pending}
									error={error}
									onOpenChange={(open) => {
										setError(null);
										setConfirmingRemove(
											open ? source.id : null,
										);
									}}
									onRemove={() =>
										void perform(() => remove(source.id))
									}
								/>
							)}
						</div>
					</div>
				))}
			</div>
			<GitHubAppSetup
				key={`${attempt}:${initialSetup?.setup_id ?? "new"}`}
				purpose="solution"
				sourceOrganizationId={scope}
				initialSetup={initialSetup}
				connectedWithApp={false}
				onPurposeDetected={onPurposeDetected}
				onSourceScopeDetected={setScope}
				onReady={() => undefined}
				onMigrated={() => {
					void sources.refetch();
				}}
			/>
		</section>
	);
}
