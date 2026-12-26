import { SolutionPermissionFailure } from "./SolutionPermissionPrecheck";
import {
	InstallSession,
	InstallFailure,
	useInstallSession,
} from "./InstallSession";
/**
 * CreateEditSolution — the single, state-driven dialog for installing a
 * Solution (create) and editing an existing install (edit).
 *
 * Create mode is destination-first: destination (workspace import vs managed
 * Solution install) is chosen before source (repository vs zip). Reactivate
 * and other fixed-destination flows skip the destination screen.
 *   - Workspace destination: a one-time snapshot preview → collision review →
 *     `workspace.bundle_import` PlatformJob. No Solution record is created and
 *     the repository is never kept connected.
 *   - Solution destination: "From a repository" previews via
 *     `previewSolutionFromRepo` and installs via `installSolutionFromRepo`;
 *     "From a zip" previews via `previewInstall` and installs via
 *     `installSolution`.
 * There is NO empty-shell "create with no content" path — content always
 * lands via a zip or a repo.
 *
 * Both sources share the read-only confirmation card (`PreviewConfirmation`):
 * the entity summary / upgrade diff / declared config values.
 *
 * Edit mode: name + Organization + outbound/inbound access + the git section.
 *
 * Git connection is driven by GitHub being configured in Settings (a saved
 * token) — there is no manual "git connected" toggle. An install is
 * git-connected exactly when it has a repository URL; the section offers to
 * create a repository named `solution-<slug>-<suffix>` via the saved token.
 */

import { useEffect, useId, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
	AppWindow,
	ArrowLeft,
	Bot,
	Database,
	FileArchive,
	FileCode,
	GitBranch,
	GitCompareArrows,
	Loader2,
	Plug,
	Plus,
	SlidersHorizontal,
	Upload,
	Workflow,
	X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogFooter,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import {
	AlertDialog,
	AlertDialogCancel,
	AlertDialogContent,
	AlertDialogDescription,
	AlertDialogFooter,
	AlertDialogHeader,
	AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { OrganizationSelect } from "@/components/forms/OrganizationSelect";
import {
	SolutionGitSourcePicker,
	SolutionGitReferencePicker,
	PrivateSolutionRepositoryFields,
} from "./SolutionGitSourcePicker";
import { useGitHubConfig, useCreateGitHubRepository } from "@/hooks/useGitHub";
import {
	installSolution,
	installSolutionFromRepo,
	previewInstall,
	previewSolutionFromRepo,
	SolutionPermissionError,
	updateSolution,
	type Solution,
	type SolutionInstallPreview,
	type SolutionRepoPreviewRequest,
	type SolutionUpdate,
	type SolutionUpgradeDiff,
} from "@/services/solutions";
import { WorkspaceImportBody } from "./WorkspaceImportBody";
import {
	ConfigValueFields,
	asConfigSchemas,
	nonBlankConfigValues,
} from "./SolutionConfigFields";
import { SolutionConnectionRequirements } from "./SolutionConnectionRequirements";
import type { components } from "@/lib/v1";

/** Pre-filled From-repository fields (e.g. from a `?repo=` deep link). */
export interface RepoPrefill {
	url: string;
	subpath?: string | null;
	ref?: string | null;
}

type CreateSolutionIntent = "install" | "update" | "reactivate";

/** Where the package lands. Lifecycle/ownership — the first decision. */
export type InstallDestination = "workspace" | "solution";
/** Where the package comes from — the second decision, after destination. */
export type InstallSource = "repo" | "zip";

type GitTracking = "ref" | "branch" | "latest_release";

function SdkAccessToggle({
	checked,
	onCheckedChange,
	id,
}: {
	checked: boolean;
	onCheckedChange: (value: boolean) => void;
	id: string;
}) {
	return (
		<div className="flex items-center justify-between gap-3 rounded-md border p-3">
			<div className="space-y-0.5">
				<Label htmlFor={id}>Allow SDK access</Label>
				<p className="text-xs text-muted-foreground">
					Publish this Solution&apos;s SDK for workflows and other
					Solutions. This does not change inbound workflow access.
				</p>
			</div>
			<Switch id={id} checked={checked} onCheckedChange={onCheckedChange} />
		</div>
	);
}
type GitAutoDeploy = "off" | "webhook" | "15m" | "hourly" | "6h" | "daily";

export type CreateEditSolutionMode =
	| {
			kind: "create";
			/**
			 * Which destination to show. When omitted (and no prefill implies
			 * one), the destination picker is shown first.
			 */
			destination?: InstallDestination;
			/**
			 * Which source to show once the destination is known. When
			 * omitted (and no `file`/`repo` prefill is present), the source
			 * picker is shown after the destination.
			 */
			source?: InstallSource;
			/** Prefilled zip (a page drop) — implies the zip source. */
			file?: File;
			/** Prefilled repo fields (a deep link) — implies the repo source. */
			repo?: RepoPrefill;
			organizationId?: string | null;
			intent?: CreateSolutionIntent;
	  }
	| { kind: "edit"; solution: Solution };

/**
 * Distinct knowledge namespaces referenced by the bundle's agents. A Solution
 * ships its agents but NOT their knowledge corpus (the documents live outside
 * the portable bundle), so a RAG-backed agent installs pointing at a namespace
 * that must be populated separately. We surface these so the install doesn't
 * LOOK complete-and-self-contained when it isn't (audit: knowledge coverage gap).
 */
function referencedKnowledgeNamespaces(
	agents: SolutionInstallPreview["agents"],
): string[] {
	const out = new Set<string>();
	for (const agent of agents ?? []) {
		const ns = (agent as { knowledge_sources?: unknown }).knowledge_sources;
		if (Array.isArray(ns)) {
			for (const n of ns) if (typeof n === "string" && n) out.add(n);
		}
	}
	return Array.from(out).sort();
}

/**
 * Parse the colliding config-value keys out of the server's ContentCollision
 * 409 detail. The backend formats it as:
 *   "Import would overwrite existing config values: A, B[; table data: T]. Re-run with replace to overwrite."
 * Returns the parsed keys when the message is a config-value collision, or
 * `null` when it is not (so the caller can fall through to other 409 handling).
 */
function parseCollisionKeys(message: string): string[] | null {
	if (!message.includes("Import would overwrite existing")) return null;
	const match = /config values:\s*([^.;]+)/.exec(message);
	if (!match) return null;
	return match[1]
		.split(",")
		.map((k) => k.trim())
		.filter((k) => k !== "");
}

/** Summary chips of what an install/preview creates. */
function EntitySummary({ preview }: { preview: SolutionInstallPreview }) {
	const items: { icon: typeof Workflow; label: string; count: number }[] = [
		{
			icon: Workflow,
			label: "workflows",
			count: preview.workflows?.length ?? 0,
		},
		{ icon: AppWindow, label: "apps", count: preview.apps?.length ?? 0 },
		{ icon: FileCode, label: "forms", count: preview.forms?.length ?? 0 },
		{ icon: Bot, label: "agents", count: preview.agents?.length ?? 0 },
		{ icon: Database, label: "tables", count: preview.tables?.length ?? 0 },
		{
			icon: SlidersHorizontal,
			label: "configs",
			count: preview.config_schemas?.length ?? 0,
		},
		{
			icon: Plug,
			label: "integrations",
			count: preview.connection_schemas?.length ?? 0,
		},
	];
	const present = items.filter((i) => i.count > 0);
	if (present.length === 0) {
		return (
			<p className="text-sm text-muted-foreground">
				This package declares no entities.
			</p>
		);
	}
	return (
		<div className="flex flex-wrap gap-2" data-testid="preview-summary">
			{present.map(({ icon: Icon, label, count }) => (
				<Badge key={label} variant="secondary" className="gap-1.5 py-1">
					<Icon className="h-3.5 w-3.5" />
					<span className="tabular-nums font-semibold">{count}</span>
					<span className="text-muted-foreground">{label}</span>
				</Badge>
			))}
		</div>
	);
}

/**
 * Non-blocking note when bundled agents reference knowledge namespaces. The
 * corpus itself isn't carried by the bundle, so the operator must populate these
 * after install or the agents retrieve from an empty store (audit: knowledge gap).
 */
function KnowledgeNamespaceNote({
	preview,
}: {
	preview: SolutionInstallPreview;
}) {
	const namespaces = referencedKnowledgeNamespaces(preview.agents);
	if (namespaces.length === 0) return null;
	return (
		<div
			className="mt-3 flex gap-2 rounded-lg border border-warning/40 bg-warning-soft p-3 text-xs"
			data-testid="knowledge-namespace-note"
		>
			<Plug className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" />
			<div>
				<p className="font-medium">Knowledge required after install</p>
				<p className="mt-0.5 text-muted-foreground">
					This solution's agents use knowledge namespace
					{namespaces.length > 1 ? "s" : ""}{" "}
					<span className="font-mono">{namespaces.join(", ")}</span>.
					The documents aren't part of the bundle — populate{" "}
					{namespaces.length > 1 ? "them" : "it"} after install or the
					agents will retrieve from an empty corpus.
				</p>
			</div>
		</div>
	);
}

/** One "Added: …" / "Removed: …" pair for an entity kind; omits empty lists. */
function DiffSection({
	label,
	added,
	removed,
}: {
	label: string;
	added: string[];
	removed: string[];
}) {
	if (added.length === 0 && removed.length === 0) return null;
	return (
		<div className="text-sm">
			<span className="font-medium">{label}</span>
			{added.length > 0 && (
				<p className="text-success">Added: {added.join(", ")}</p>
			)}
			{removed.length > 0 && (
				<p className="text-destructive">
					Removed: {removed.join(", ")}
				</p>
			)}
		</div>
	);
}

/** Render a config declaration change as "KEY: secret→string, required→optional". */
function describeConfigChange(
	change: components["schemas"]["SolutionConfigSchemaChange"],
): string {
	const parts: string[] = [];
	if (change.from.type !== change.to.type) {
		parts.push(`${change.from.type}→${change.to.type}`);
	}
	if (change.from.required !== change.to.required) {
		parts.push(
			change.from.required ? "required→optional" : "optional→required",
		);
	}
	return `${change.key}: ${parts.join(", ")}`;
}

/** What an upgrade changes, per entity type plus config declarations. */
export function UpgradeDiffView({ diff }: { diff: SolutionUpgradeDiff }) {
	const entitySections: { label: string; key: keyof SolutionUpgradeDiff }[] =
		[
			{ label: "Workflows", key: "workflows" },
			{ label: "Apps", key: "apps" },
			{ label: "Forms", key: "forms" },
			{ label: "Agents", key: "agents" },
			{ label: "Tables", key: "tables" },
		];
	const configs = diff.config_schemas;
	const hasConfigDiff =
		(configs?.added?.length ?? 0) > 0 ||
		(configs?.removed?.length ?? 0) > 0 ||
		(configs?.changed?.length ?? 0) > 0;
	const hasEntityDiff = entitySections.some(({ key }) => {
		const d = diff[key] as SolutionUpgradeDiff["workflows"] | undefined;
		return (d?.added?.length ?? 0) > 0 || (d?.removed?.length ?? 0) > 0;
	});
	if (!hasEntityDiff && !hasConfigDiff) {
		return (
			<p className="text-sm text-muted-foreground">
				No entity or configuration changes.
			</p>
		);
	}
	return (
		<div className="space-y-3" data-testid="upgrade-diff">
			{entitySections.map(({ label, key }) => {
				const d = diff[key] as
					SolutionUpgradeDiff["workflows"] | undefined;
				return (
					<DiffSection
						key={key}
						label={label}
						added={d?.added ?? []}
						removed={d?.removed ?? []}
					/>
				);
			})}
			{hasConfigDiff && configs && (
				<div className="text-sm">
					<span className="font-medium">Configs</span>
					{(configs.added?.length ?? 0) > 0 && (
						<p className="text-success">
							Added: {(configs.added ?? []).join(", ")}
						</p>
					)}
					{(configs.removed?.length ?? 0) > 0 && (
						<p className="text-destructive">
							Removed: {(configs.removed ?? []).join(", ")}
						</p>
					)}
					{(configs.changed ?? []).map((change) => (
						<p key={change.key} className="text-muted-foreground">
							{describeConfigChange(change)}
						</p>
					))}
				</div>
			)}
		</div>
	);
}

/** Random 6-char suffix for suggested repository names. */
function repoSuffix(): string {
	return Math.random().toString(36).slice(2, 8);
}

/**
 * Repository connection for an install (Edit dialog). GitHub must be configured
 * in Settings (a saved token) to back an install with a repo.
 *
 * Connecting: enter a repo URL (+ optional subfolder / ref) and save. Saving a
 * URL on a disconnected install marks it git-connected.
 *
 * Disconnecting: the "Disconnect" action clears the URL and flips the install
 * back to manual (CLI-writable / deploy-allowed). Reconnecting is just editing
 * the URL/subpath/ref of an already-connected install — the normal save.
 */
function GitRepoSection({
	slug,
	connected,
	repoUrl,
	subpath,
	gitRef,
	gitTracking,
	gitAutoDeploy,
	webhookEnabled,
	legacyRef,
	organizationId,
	onRepoUrlChange,
	onSubpathChange,
	onRefChange,
	onTrackingChange,
	onAutoDeployChange,
	onDisconnect,
}: {
	slug: string | null;
	connected: boolean;
	repoUrl: string;
	subpath: string;
	gitRef: string;
	gitTracking: GitTracking;
	gitAutoDeploy: GitAutoDeploy;
	webhookEnabled: boolean;
	legacyRef: boolean;
	organizationId: string | null;
	onRepoUrlChange: (url: string) => void;
	onSubpathChange: (subpath: string) => void;
	onRefChange: (gitRef: string) => void;
	onTrackingChange: (tracking: GitTracking) => void;
	onAutoDeployChange: (autoDeploy: GitAutoDeploy) => void;
	onDisconnect: () => void;
}) {
	const repoUrlId = useId();
	const { data: ghConfig, isLoading, isError } = useGitHubConfig();
	const createRepo = useCreateGitHubRepository();
	const tokenSaved = ghConfig?.token_saved === true;

	const suggestedName = `solution-${slug || "install"}-${repoSuffix()}`;

	return (
		<div
			className="space-y-2 rounded-[var(--bf-radius-surface)] border p-3"
			data-testid="git-section"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div className="flex items-center gap-2 text-sm font-medium">
					<GitBranch className="h-4 w-4 text-muted-foreground" />
					Repository connection
				</div>
				<Badge variant="outline">
					{connected ? "Connected" : "Not connected"}
				</Badge>
			</div>
			{connected ? (
				<p className="text-xs text-muted-foreground">
					This install pulls its content from a repository. Disconnect
					to make it manual (CLI-writable) again.
				</p>
			) : (
				<p className="text-xs text-muted-foreground">
					Enter a repository URL and save to connect this install to
					git.
				</p>
			)}
			<Label htmlFor={repoUrlId}>Repository URL</Label>
			<Input
				id={repoUrlId}
				data-testid="git-repo-url"
				value={repoUrl}
				placeholder="https://github.com/org/repo"
				onChange={(e) => onRepoUrlChange(e.target.value)}
			/>
			<div className="space-y-1">
				<div className="space-y-1">
					<Label htmlFor="git-subpath" className="text-xs">
						Subfolder
					</Label>
					<Input
						id="git-subpath"
						data-testid="git-repo-subpath"
						value={subpath}
						placeholder="solutions/my-solution"
						onChange={(e) => onSubpathChange(e.target.value)}
					/>
				</div>
			</div>
			<SolutionGitReferencePicker
				repoUrl={repoUrl}
				organizationId={organizationId}
				sourceId={null}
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
			<div className="flex flex-wrap items-center gap-2">
				{tokenSaved && !isLoading && !isError && (
					<>
						<p className="text-xs text-muted-foreground [overflow-wrap:anywhere]">
							New repository:{" "}
							<span className="font-mono text-foreground">
								{suggestedName}
							</span>
						</p>
						<Button
							type="button"
							variant="outline"
							className="min-h-11 h-auto max-w-full whitespace-normal [overflow-wrap:anywhere]"
							data-testid="create-repo"
							disabled={createRepo.isPending}
							onClick={() =>
								createRepo.mutate(
									{
										body: {
											name: suggestedName,
											description:
												`Bifrost Solution ${slug ?? ""}`.trim(),
											private: true,
										},
									},
									{
										onSuccess: (repo) => {
											onRepoUrlChange(repo.url);
											toast.success(
												`Created ${repo.full_name}`,
											);
										},
										onError: (err: unknown) => {
											toast.error(
												err instanceof Error
													? err.message
													: "Failed to create repository",
											);
										},
									},
								)
							}
						>
							{createRepo.isPending ? (
								<Loader2
									aria-hidden="true"
									className="mr-1.5 h-3.5 w-3.5 animate-spin motion-reduce:animate-none"
								/>
							) : (
								<Plus className="mr-1.5 h-3.5 w-3.5" />
							)}
							{createRepo.isPending
								? "Creating repository…"
								: "Create repository"}
						</Button>
					</>
				)}
				{connected && (
					<Button
						type="button"
						variant="ghost"
						size="sm"
						data-testid="git-disconnect"
						className="min-h-11 text-destructive hover:text-destructive"
						onClick={onDisconnect}
					>
						Disconnect
					</Button>
				)}
			</div>
		</div>
	);
}

function SolutionGitSection(
	props: Parameters<typeof GitRepoSection>[0] & {
		organizationId: string | null;
		sourceId: string | null;
		onSourceIdChange: (id: string | null) => void;
		onWebhookEnabledChange: (enabled: boolean) => void;
	},
) {
	return (
		<div className="space-y-3">
			<SolutionGitSourcePicker
				organizationId={props.organizationId}
				sourceId={props.sourceId}
				repoUrl={props.repoUrl}
				onChange={(sourceId, url, branch, webhookEnabled) => {
					props.onSourceIdChange(sourceId);
					if (url !== undefined) props.onRepoUrlChange(url);
					props.onAutoDeployChange("off");
					props.onRefChange(
						props.gitTracking === "branch" ? (branch ?? "") : "",
					);
					if (webhookEnabled !== undefined)
						props.onWebhookEnabledChange(webhookEnabled);
				}}
				onWebhookEnabledChange={props.onWebhookEnabledChange}
			/>
			{props.sourceId !== null ? (
				<PrivateSolutionRepositoryFields
					repoUrl={props.repoUrl}
					subpath={props.subpath}
					gitRef={props.gitRef}
					gitTracking={props.gitTracking}
					gitAutoDeploy={props.gitAutoDeploy}
					webhookEnabled={props.webhookEnabled}
					legacyRef={props.legacyRef}
					organizationId={props.organizationId}
					sourceId={props.sourceId}
					onSubpathChange={props.onSubpathChange}
					onRefChange={props.onRefChange}
					onTrackingChange={props.onTrackingChange}
					onAutoDeployChange={props.onAutoDeployChange}
					onDisconnect={props.onDisconnect}
				/>
			) : (
				<GitRepoSection {...props} />
			)}
		</div>
	);
}

/**
 * A manual install becomes Git-managed only after its proposed source has been
 * read and shown to the operator. The server validates the same source again
 * while saving, so this is a review step rather than a trust boundary.
 */
function GitConnectionConfirmDialog({
	open,
	solutionSlug,
	preview,
	loading,
	retrying,
	previewError,
	onRetryPreview,
	onClose,
	onConfirm,
	pending,
}: {
	open: boolean;
	solutionSlug: string;
	preview: SolutionInstallPreview | undefined;
	loading: boolean;
	retrying: boolean;
	previewError: boolean;
	onRetryPreview: () => void;
	onClose: () => void;
	onConfirm: () => void;
	pending: boolean;
}) {
	const sourceMatchesInstall = preview?.slug === solutionSlug;
	return (
		<AlertDialog open={open} onOpenChange={(next) => !next && onClose()}>
			<AlertDialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl">
				<AlertDialogHeader>
					<AlertDialogTitle>Connect Git?</AlertDialogTitle>
					<AlertDialogDescription>
						Git becomes this Solution&apos;s only writer. Future
						updates pull and replace its installed content from this
						repository.
					</AlertDialogDescription>
				</AlertDialogHeader>
				<div
					className="max-h-[40dvh] overflow-y-auto"
					data-testid="git-connect-preview"
				>
					{loading ? (
						<p
							role="status"
							className="flex items-center gap-2 text-sm text-muted-foreground"
						>
							<Loader2
								aria-hidden="true"
								className="size-4 animate-spin motion-reduce:animate-none"
							/>
							Reviewing repository contents…
						</p>
					) : previewError ? (
						<div className="space-y-3">
							<p
								role="alert"
								className="text-sm text-destructive"
							>
								Couldn&apos;t preview this repository. Review it
								before connecting Git.
							</p>
							<Button
								type="button"
								variant="outline"
								disabled={retrying || pending}
								onClick={onRetryPreview}
							>
								Retry preview
							</Button>
						</div>
					) : !sourceMatchesInstall ? (
						<p role="alert" className="text-sm text-destructive">
							This repository declares{" "}
							{preview?.slug
								? `“${preview.slug}”`
								: "no Solution slug"}
							, not “{solutionSlug}”. It can&apos;t manage this
							install.
						</p>
					) : (
						<div className="space-y-3">
							<p className="text-sm">
								Repository declares{" "}
								<span className="font-semibold">
									{preview.name ?? solutionSlug}
								</span>
								{preview.version
									? ` · v${preview.version}`
									: ""}
								.
							</p>
							<UpgradeDiffView diff={preview.diff ?? {}} />
						</div>
					)}
				</div>
				<AlertDialogFooter>
					<AlertDialogCancel disabled={pending}>
						Cancel
					</AlertDialogCancel>
					<Button
						type="button"
						disabled={
							pending ||
							loading ||
							retrying ||
							previewError ||
							!sourceMatchesInstall
						}
						onClick={onConfirm}
					>
						{pending ? "Connecting…" : "Connect Git"}
					</Button>
				</AlertDialogFooter>
			</AlertDialogContent>
		</AlertDialog>
	);
}

export function CreateEditSolution({
	mode,
	open,
	onClose,
	onSaved,
}: {
	mode: CreateEditSolutionMode;
	open: boolean;
	onClose: () => void;
	/** Called after a successful install (with the created install) or edit. */
	onSaved: (solution: Solution) => void;
}) {
	if (mode.kind === "edit")
		return open ? (
			<EditBody
				key={mode.solution.id}
				solution={mode.solution}
				onClose={onClose}
				onSaved={onSaved}
			/>
		) : null;
	return (
		<InstallSession open={open} onClose={onClose}>
			<CreateDispatch mode={mode} onClose={onClose} onSaved={onSaved} />
		</InstallSession>
	);
}

/**
 * Decides which create surface to show: destination first (the lifecycle /
 * ownership decision), then source, then the per-path body. A prefilled
 * `file`/`repo` (or an explicit `destination`/`source`) skips the
 * corresponding picker. Reactivate has a fixed destination and skips the
 * destination screen.
 */
function CreateDispatch({
	mode,
	onClose,
	onSaved,
}: {
	mode: Extract<CreateEditSolutionMode, { kind: "create" }>;
	onClose: () => void;
	onSaved: (solution: Solution) => void;
}) {
	const intent = mode.intent ?? "install";
	const fixedDestination: InstallDestination | null =
		intent === "reactivate" ? "solution" : null;
	// A dropped/picked file is a zip, but its destination is unknown — the
	// destination picker keeps it and the source screen is skipped. A repo
	// prefill implies the managed repo path (deep links target installs).
	const initialDestination: InstallDestination | null =
		fixedDestination ?? mode.destination ?? (mode.repo ? "solution" : null);
	const initialSource: InstallSource | null =
		intent === "reactivate"
			? "zip"
			: (mode.source ?? (mode.repo ? "repo" : mode.file ? "zip" : null));
	const [destination, setDestination] = useState<InstallDestination | null>(
		initialDestination,
	);
	const [source, setSource] = useState<InstallSource | null>(initialSource);
	// Pickers stay compact; WorkspaceImportBody widens the dialog for upload
	// fields and the review table.

	const orgId = mode.organizationId ?? null;
	const lockOrganization = mode.organizationId !== undefined;

	if (destination === null) {
		return <DestinationPicker intent={intent} onPick={setDestination} />;
	}
	if (source === null) {
		return (
			<SourcePicker
				intent={intent}
				destination={destination}
				onPick={setSource}
				onBack={
					fixedDestination === null
						? () => setDestination(null)
						: null
				}
			/>
		);
	}
	if (destination === "workspace") {
		return (
			<WorkspaceImportBody
				source={source}
				initialRepo={mode.repo ?? null}
				initialFile={mode.file ?? null}
				onBack={() => setSource(null)}
				onClose={onClose}
			/>
		);
	}
	if (source === "repo") {
		return (
			<RepoBody
				initialRepo={mode.repo ?? null}
				initialOrgId={mode.organizationId}
				lockOrganization={lockOrganization}
				intent={intent}
				onClose={onClose}
				onSaved={onSaved}
			/>
		);
	}
	return (
		<CreateBody
			initialFile={mode.file ?? null}
			initialOrgId={orgId}
			lockOrganization={lockOrganization}
			intent={intent}
			onClose={onClose}
			onSaved={onSaved}
		/>
	);
}

/** Step 1: destination — the lifecycle/ownership decision. Two equal choices. */
function DestinationPicker({
	intent,
	onPick,
}: {
	intent: CreateSolutionIntent;
	onPick: (d: InstallDestination) => void;
}) {
	const options: {
		destination: InstallDestination;
		icon: typeof GitBranch;
		title: string;
		description: string;
		testid: string;
	}[] = [
		{
			destination: "workspace",
			icon: GitCompareArrows,
			title: "Import into workspace",
			description:
				"Bring definitions and source into your chosen workspace scope with uncommitted Git changes.",
			testid: "destination-workspace",
		},
		{
			destination: "solution",
			icon: AppWindow,
			title: "Import as a Solution",
			description:
				"Create or update an isolated, lifecycle-managed Solution installation.",
			testid: "destination-solution",
		},
	];
	return (
		<>
			<DialogHeader>
				<DialogTitle>
					{intent === "reactivate"
						? "Reactivate Solution"
						: intent === "update"
							? "Update Solution"
							: "Install Solution"}
				</DialogTitle>
				<DialogDescription>
					Choose where this package should go.
				</DialogDescription>
			</DialogHeader>
			<div
				className="grid grid-cols-2 gap-3"
				data-testid="destination-picker"
			>
				{options.map(
					({
						destination,
						icon: Icon,
						title,
						description,
						testid,
					}) => (
						<button
							key={destination}
							type="button"
							data-testid={testid}
							onClick={() => onPick(destination)}
							className="flex w-full flex-col gap-2 rounded-lg border p-4 text-left transition-colors hover:border-primary/60 hover:bg-accent/30 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
						>
							<Icon className="size-6 shrink-0 text-primary" />
							<div className="min-w-0 flex-1">
								<p className="text-sm font-semibold">{title}</p>
								<p className="text-xs text-muted-foreground">
									{description}
								</p>
							</div>
						</button>
					),
				)}
			</div>
		</>
	);
}

/** Step 2: source — the same two package origins for either destination. */
function SourcePicker({
	intent,
	destination,
	onPick,
	onBack,
}: {
	intent: CreateSolutionIntent;
	destination: InstallDestination;
	onPick: (s: InstallSource) => void;
	onBack: (() => void) | null;
}) {
	const options: {
		source: InstallSource;
		icon: typeof GitBranch;
		title: string;
		description: string;
		testid: string;
	}[] = [
		{
			source: "repo",
			icon: GitBranch,
			title: "From a repository",
			description:
				destination === "workspace"
					? "Import a one-time snapshot from a Git repository — the repository is not kept connected."
					: "Connect a repository to install and receive updates.",
			testid: "source-repo",
		},
		{
			source: "zip",
			icon: FileArchive,
			title: "From a zip",
			description:
				destination === "workspace"
					? "Import a one-time snapshot from an exported Solution .zip on your machine."
					: "Install a Solution from a ZIP file on your device.",
			testid: "source-zip",
		},
	];
	return (
		<>
			<DialogHeader>
				<DialogTitle>
					{intent === "reactivate"
						? "Reactivate Solution"
						: intent === "update"
							? "Update Solution"
							: destination === "workspace"
								? "Import into workspace"
								: "Install Solution"}
				</DialogTitle>
				<DialogDescription>
					Choose where this package comes from.
				</DialogDescription>
			</DialogHeader>
			<div className="grid grid-cols-2 gap-3" data-testid="source-picker">
				{options.map(
					({ source, icon: Icon, title, description, testid }) => (
						<button
							key={source}
							type="button"
							data-testid={testid}
							onClick={() => onPick(source)}
							className="flex w-full flex-col gap-2 rounded-lg border p-4 text-left transition-colors hover:border-primary/60 hover:bg-accent/30 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
						>
							<Icon className="size-6 shrink-0 text-primary" />
							<div className="min-w-0 flex-1">
								<p className="text-sm font-semibold">{title}</p>
								<p className="text-xs text-muted-foreground">
									{description}
								</p>
							</div>
						</button>
					),
				)}
			</div>
			{onBack && (
				<div className="pt-3">
					<Button type="button" variant="ghost" onClick={onBack}>
						<ArrowLeft className="mr-1 size-4" />
						Back
					</Button>
				</div>
			)}
		</>
	);
}

/**
 * The read-only confirmation card shared by the zip and repo install paths:
 * entity summary (fresh) or upgrade diff, then the declared configuration.
 *
 * `configMode` controls the configuration section:
 *   - "edit" (zip path): editable config-value inputs + the full-backup
 *     password prompt, since the zip install carries values and a password.
 *   - "declare" (repo path): a read-only list of declared config keys. The
 *     from-repo install doesn't take values up front — they're set afterward
 *     from the install's Setup/Details — so showing inputs here would be a lie.
 */
function PreviewConfirmation({
	preview,
	configMode,
	configValues,
	onConfigChange,
	backupPassword,
	onBackupPasswordChange,
}: {
	preview: SolutionInstallPreview;
	configMode: "edit" | "declare";
	configValues?: Record<string, string>;
	onConfigChange?: (key: string, value: string) => void;
	backupPassword?: string;
	onBackupPasswordChange?: (value: string) => void;
}) {
	const declaredConfigs = asConfigSchemas(preview.config_schemas);
	const isUpgrade = (preview.existing_install ?? null) !== null;
	return (
		<>
			{isUpgrade ? (
				<UpgradeDiffView diff={preview.diff ?? {}} />
			) : (
				<div>
					<p className="text-sm">
						This will install{" "}
						<span className="font-semibold">
							{preview.name ?? "this Solution"}
						</span>
						{preview.slug ? (
							<span className="text-muted-foreground">
								{" "}
								({preview.slug})
							</span>
						) : null}
						.
					</p>
					<div className="mt-3">
						<EntitySummary preview={preview} />
					</div>
					<KnowledgeNamespaceNote preview={preview} />
				</div>
			)}

			<SolutionConnectionRequirements
				requirements={preview.connection_requirements ?? []}
			/>

			{configMode === "edit" && preview.requires_password && (
				<div className="space-y-2 rounded-lg border p-3">
					<p className="text-sm font-medium">
						Backup password required
					</p>
					<p className="text-xs text-muted-foreground">
						This is a full backup. Enter the password used when it
						was exported.
					</p>
					<div className="space-y-1">
						<Label htmlFor="backup-password">Password</Label>
						<Input
							id="backup-password"
							data-testid="backup-password-input"
							type="password"
							value={backupPassword ?? ""}
							onChange={(e) =>
								onBackupPasswordChange?.(e.target.value)
							}
							placeholder="Export password"
						/>
					</div>
				</div>
			)}

			{declaredConfigs.length > 0 && (
				<div className="space-y-3" data-testid="config-section">
					<p className="text-sm font-medium">Configuration</p>
					{configMode === "declare" ? (
						<div className="space-y-2">
							{declaredConfigs.map((cfg) => (
								<div key={cfg.key} className="text-sm">
									<span className="font-mono font-medium">
										{cfg.key}
									</span>
									{cfg.required && (
										<span
											className="ml-1 text-destructive"
											aria-hidden
										>
											*
										</span>
									)}
									{cfg.description && (
										<p className="text-xs text-muted-foreground">
											{cfg.description}
										</p>
									)}
								</div>
							))}
							<p className="text-xs text-muted-foreground">
								Set these values after installing, from the
								install's configuration.
							</p>
						</div>
					) : (
						<ConfigValueFields
							configs={declaredConfigs.map((cfg) => ({
								...cfg,
								required: false,
							}))}
							values={configValues ?? {}}
							onChange={(key, value) =>
								onConfigChange?.(key, value)
							}
						/>
					)}
				</div>
			)}
		</>
	);
}

function CreateBody({
	initialFile,
	initialOrgId,
	lockOrganization,
	intent,
	onClose,
	onSaved,
}: {
	initialFile: File | null;
	initialOrgId: string | null;
	lockOrganization: boolean;
	intent: CreateSolutionIntent;
	onClose: () => void;
	onSaved: (solution: Solution) => void;
}) {
	const session = useInstallSession();
	const queryClient = useQueryClient();
	const fileInputRef = useRef<HTMLInputElement>(null);

	const [file, setFile] = useState<File | null>(initialFile);
	const [orgId, setOrgId] = useState<string | null>(initialOrgId);
	const [preview, setPreview] = useState<SolutionInstallPreview | null>(null);
	const [previewError, setPreviewError] = useState<string | null>(null);
	const [previewLoading, setPreviewLoading] = useState(false);
	const [installError, setInstallError] = useState<string | null>(null);
	const [configValues, setConfigValues] = useState<Record<string, string>>(
		{},
	);
	const [backupPassword, setBackupPassword] = useState("");
	const [downgradeConfirm, setDowngradeConfirm] = useState(false);
	// Colliding config-value keys parsed from a ContentCollision 409. When
	// non-null, the replace-secrets confirmation prompt is shown; confirming
	// re-runs the install with replaceSecrets=true.
	const [collisionKeys, setCollisionKeys] = useState<string[] | null>(null);
	const [gitRepoUrl, setGitRepoUrl] = useState("");
	const [gitSourceId, setGitSourceId] = useState<string | null>(null);
	const [gitSubpath, setGitSubpath] = useState("");
	const [gitRef, setGitRef] = useState("");
	const [gitTracking, setGitTracking] = useState<GitTracking>("branch");
	const [gitAutoDeploy, setGitAutoDeploy] = useState<GitAutoDeploy>("off");
	const [webhookEnabled, setWebhookEnabled] = useState(false);
	const [allowSdkAccess, setAllowSdkAccess] = useState(true);
	const [dragging, setDragging] = useState(false);

	// Monotonic guard so a stale preview response (scope changed while one was
	// in flight) can't clobber a newer one.
	const previewSeq = useRef(0);

	// Kick the preview exactly once for a PREFILLED file (page drop). Files
	// picked through the dialog preview via pickFile — the ref starts "fired"
	// when there is nothing prefilled so this effect never double-previews.
	const initialPreviewFired = useRef(initialFile === null);
	useEffect(() => {
		if (file && !initialPreviewFired.current) {
			initialPreviewFired.current = true;
			void runPreview(file, orgId);
		}
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [file]);

	async function runPreview(f: File, scope: string | null) {
		const seq = ++previewSeq.current;
		setPreviewLoading(true);
		try {
			const data = await previewInstall(f, {
				organizationId: scope ?? "",
			});
			if (seq !== previewSeq.current) return;
			setPreview(data);
			setPreviewError(null);
		} catch (err: unknown) {
			if (seq !== previewSeq.current) return;
			// Disarm the previous scope's preview: leaving it set would enable
			// Install into a scope that was never successfully previewed.
			setPreview(null);
			setPreviewError(
				err instanceof Error ? err.message : "Failed to read package",
			);
		} finally {
			if (seq === previewSeq.current) setPreviewLoading(false);
		}
	}

	function pickFile(f: File) {
		setFile(f);
		setPreview(null);
		setPreviewError(null);
		setInstallError(null);
		setDowngradeConfirm(false);
		setConfigValues({});
		setBackupPassword("");
		void runPreview(f, orgId);
	}

	const installMutation = useMutation({
		onSettled: session.finish,
		onMutate: () => setInstallError(null),
		mutationFn: ({
			force,
			replaceSecrets,
		}: {
			force: boolean;
			replaceSecrets?: boolean;
		}) => {
			if (!file) throw new Error("No file selected");
			return installSolution({
				file,
				organizationId: orgId ?? "",
				configValues: nonBlankConfigValues(configValues),
				force,
				replaceSecrets,
				password: backupPassword.trim() || undefined,
				reactivate: intent === "reactivate",
				allowSdkAccess,
			});
		},
		onSuccess: async (created) => {
			// Git connection is part of the create flow: stamp the repo URL on
			// the new install before reporting success.
			let result = created;
			const url = gitRepoUrl.trim();
			if (url) {
				try {
					result = await updateSolution(created.id, {
						git_repo_url: url,
						git_source_id: gitSourceId,
						git_connected: true,
						repo_subpath: gitSubpath.trim() || null,
						git_ref:
							gitTracking === "latest_release"
								? null
								: gitRef.trim() || null,
						git_tracking: gitTracking,
						git_auto_deploy: gitAutoDeploy,
					} as SolutionUpdate);
				} catch (err: unknown) {
					toast.error(
						err instanceof Error
							? `Installed, but failed to connect git: ${err.message}`
							: "Installed, but failed to connect git",
					);
				}
			}
			queryClient.invalidateQueries({ queryKey: ["solutions"] });
			toast.success(
				preview?.existing_install
					? `Upgraded ${created.name}`
					: `Installed ${created.name}`,
			);
			onSaved(result);
		},
		onError: (err: unknown) => {
			if (err instanceof SolutionPermissionError) {
				setDowngradeConfirm(false);
				setCollisionKeys(null);
				setPreview((current) =>
					current && { ...current, missing_permissions: err.missing }
				);
				return;
			}
			const status = (err as { status?: number }).status;
			const message =
				err instanceof Error ? err.message : "Failed to install";
			if (message.includes("older than installed")) {
				// Server's downgrade guard (409) — ask before forcing.
				setInstallError(null);
				setDowngradeConfirm(true);
				return;
			}
			if (status === 409) {
				const keys = parseCollisionKeys(message);
				if (keys) {
					// ContentCollision (409) — confirm before overwriting existing
					// secret config values, then re-run with replaceSecrets=true.
					setInstallError(null);
					setCollisionKeys(keys);
					return;
				}
			}
			if (status === 422) {
				// Wrong/missing password for a full-backup zip carrying secrets.
				// Clear the entered password so the user can re-type it; the
				// password field stays visible (preview.requires_password is still
				// true) so they can correct it and retry.
				setBackupPassword("");
				setInstallError(
					"Incorrect password — please enter the backup password and try again.",
				);
				return;
			}
			setInstallError(message);
		},
	});

	const missingPermissions = preview?.missing_permissions ?? [];
	const permissionsBlocked = missingPermissions.length > 0;

	const existingInstall = preview?.existing_install ?? null;
	const isUpgrade = existingInstall !== null;

	return (
		<>
			<DialogHeader>
				<DialogTitle>
					{isUpgrade && existingInstall
						? `Upgrade ${existingInstall.name} v${existingInstall.version ?? "?"} → v${preview?.version ?? "?"}`
						: intent === "reactivate"
							? "Reactivate Solution"
							: intent === "update"
								? "Update Solution"
								: "Install Solution"}
				</DialogTitle>
				<DialogDescription>
					{isUpgrade
						? "This package upgrades an existing install in place. Review the changes below."
						: intent === "reactivate"
							? "Choose the exported package for this inactive install. Confirming reactivates the existing install in place."
							: intent === "update"
								? "Choose a package to update this install in place."
								: "Choose a package and an organization, then review what it creates."}
				</DialogDescription>
			</DialogHeader>

			<input
				ref={fileInputRef}
				type="file"
				accept=".zip,application/zip"
				className="hidden"
				data-testid="install-file-input"
				onChange={(e) => {
					const f = e.target.files?.[0];
					if (f) pickFile(f);
					e.target.value = "";
				}}
			/>

			<div className="space-y-5">
				{/* Package dropzone / selected file */}
				{file ? (
					<div className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2">
						<div className="flex min-w-0 items-center gap-2 text-sm">
							<FileArchive className="h-4 w-4 shrink-0 text-muted-foreground" />
							<span className="truncate font-medium">
								{file.name}
							</span>
						</div>
						<Button
							type="button"
							variant="ghost"
							size="icon"
							className="size-11"
							aria-label="Remove file"
							onClick={() => {
								setFile(null);
								setInstallError(null);
								setPreview(null);
								setPreviewError(null);
								setDowngradeConfirm(false);
								setBackupPassword("");
								previewSeq.current++;
								setPreviewLoading(false);
							}}
						>
							<X className="h-4 w-4" />
						</Button>
					</div>
				) : (
					<button
						type="button"
						data-testid="dialog-dropzone"
						onClick={() => fileInputRef.current?.click()}
						onDragOver={(e) => {
							e.preventDefault();
							setDragging(true);
						}}
						onDragLeave={() => setDragging(false)}
						onDrop={(e) => {
							e.preventDefault();
							setDragging(false);
							const f = e.dataTransfer?.files?.[0];
							if (f) pickFile(f);
						}}
						className={
							"flex w-full flex-col items-center justify-center rounded-lg border-2 border-dashed py-8 text-center transition-colors " +
							(dragging
								? "border-primary bg-accent/40"
								: "hover:border-primary/60 hover:bg-accent/30")
						}
					>
						<Upload className="h-8 w-8 text-muted-foreground" />
						<p className="mt-2 text-sm font-medium">
							Drop a Solution .zip here
						</p>
						<p className="text-xs text-muted-foreground">
							or click to choose a file
						</p>
					</button>
				)}

				{/* Organization — standard selector, always at the top. An upgrade
				    targets the existing install's scope; re-picking would create
				    nothing, so it is hidden then. */}
				{!isUpgrade && !lockOrganization && (
					<div className="space-y-2">
						<Label>Organization</Label>
						<OrganizationSelect
							value={orgId}
							onChange={(value) => {
								const next = value ?? null;
								setOrgId(next);
								// Re-preview at the selected scope so an existing
								// install there is caught and surfaced as an upgrade.
								if (file) void runPreview(file, next);
							}}
							showGlobal
						/>
					</div>
				)}

				<SdkAccessToggle
					id="install-sdk-access"
					checked={allowSdkAccess}
					onCheckedChange={setAllowSdkAccess}
				/>

				{previewLoading ? (
					<div className="flex items-center gap-2 py-4 text-muted-foreground">
						<Loader2 className="h-4 w-4 animate-spin motion-reduce:animate-none" />
						Reading package…
					</div>
				) : previewError ? (
					<div className="space-y-3">
						<InstallFailure message={previewError} />
						<Button
							variant="outline"
							className="min-h-11"
							onClick={() => {
								if (file) void runPreview(file, orgId);
							}}
						>
							Retry package preview
						</Button>
					</div>
				) : preview && downgradeConfirm ? (
					<div
						data-testid="downgrade-confirm"
						className="space-y-2 py-2"
					>
						<p className="text-sm font-medium">
							This is a DOWNGRADE: v
							{existingInstall?.version ?? "?"} → v
							{preview.version ?? "?"}. Replace anyway?
						</p>
						<p className="text-xs text-muted-foreground">
							The installed version is newer than this package.
							Replacing it will overwrite the install's content
							with the older version.
						</p>
					</div>
				) : preview ? (
					<>
						<PreviewConfirmation
							preview={preview}
							configMode="edit"
							configValues={configValues}
							onConfigChange={(key, value) =>
								setConfigValues((prev) => ({
									...prev,
									[key]: value,
								}))
							}
							backupPassword={backupPassword}
							onBackupPasswordChange={setBackupPassword}
						/>

						{!isUpgrade && (
							<SolutionGitSection
								organizationId={orgId}
								sourceId={gitSourceId}
								onSourceIdChange={setGitSourceId}
								slug={preview.slug ?? null}
								connected={gitRepoUrl.trim() !== ""}
								repoUrl={gitRepoUrl}
								subpath={gitSubpath}
								gitRef={gitRef}
								gitTracking={gitTracking}
								gitAutoDeploy={gitAutoDeploy}
								webhookEnabled={webhookEnabled}
								legacyRef={false}
								onTrackingChange={setGitTracking}
								onAutoDeployChange={setGitAutoDeploy}
								onWebhookEnabledChange={setWebhookEnabled}
								onRepoUrlChange={setGitRepoUrl}
								onSubpathChange={setGitSubpath}
								onRefChange={setGitRef}
								onDisconnect={() => {
									setGitSourceId(null);
									setGitRepoUrl("");
									setGitSubpath("");
									setGitRef("");
								}}
							/>
						)}
					</>
				) : null}
			</div>

			{installError && !collisionKeys && (
				<InstallFailure message={installError} />
			)}
			{permissionsBlocked && <SolutionPermissionFailure missing={missingPermissions} />}
			<DialogFooter>
				{downgradeConfirm ? (
					<>
						<Button
							variant="outline"
							onClick={() => setDowngradeConfirm(false)}
							disabled={installMutation.isPending}
						>
							Cancel
						</Button>
						<Button
							variant="destructive"
							onClick={() =>
								session.run(() =>
									installMutation.mutate({ force: true }),
								)
							}
							disabled={installMutation.isPending}
							data-testid="confirm-downgrade"
						>
							{installMutation.isPending && (
								<Loader2 className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none" />
							)}
							Replace anyway
						</Button>
					</>
				) : (
					<>
						<Button
							variant="outline"
							onClick={onClose}
							disabled={installMutation.isPending}
						>
							Cancel
						</Button>
						{permissionsBlocked ? (
							<Button disabled={previewLoading} onClick={() => file && void runPreview(file, orgId)}>
								Check Again
							</Button>
						) : (
							<Button
								onClick={() =>
									session.run(() =>
										installMutation.mutate({ force: false }),
									)
								}
								disabled={
									!preview ||
									previewLoading ||
									installMutation.isPending
								}
								data-testid="confirm-install"
							>
								{installMutation.isPending && (
									<Loader2 className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none" />
								)}
								{isUpgrade
									? "Upgrade"
									: intent === "reactivate"
										? "Reactivate"
										: "Install"}
							</Button>
						)}

					</>
				)}
			</DialogFooter>

			{/* Replace-secrets confirmation (ContentCollision 409). Confirming
			    re-runs the install with replaceSecrets=true. */}
			<AlertDialog
				open={collisionKeys !== null}
				onOpenChange={(o) => {
					if (!o && !session.pending) setCollisionKeys(null);
				}}
			>
				<AlertDialogContent
					className="max-h-[90dvh] overflow-y-auto"
					data-testid="replace-secrets-prompt"
				>
					<AlertDialogHeader>
						<AlertDialogTitle>
							Replace existing secret values?
						</AlertDialogTitle>
						<AlertDialogDescription>
							This solution already has values for:{" "}
							<span className="font-mono font-medium">
								{collisionKeys?.join(", ")}
							</span>
							. Replacing them overwrites the existing secret
							config values with the ones from this package.
						</AlertDialogDescription>
					</AlertDialogHeader>
					{installError && <InstallFailure message={installError} />}
					<AlertDialogFooter>
						<AlertDialogCancel
							disabled={session.pending}
							onClick={() => setCollisionKeys(null)}
						>
							Keep existing
						</AlertDialogCancel>
						<Button
							variant="destructive"
							disabled={session.pending}
							data-testid="confirm-replace-secrets"
							onClick={() => {
								session.run(() =>
									installMutation.mutate({
										force: false,
										replaceSecrets: true,
									}),
								);
							}}
						>
							Replace secrets
						</Button>
					</AlertDialogFooter>
				</AlertDialogContent>
			</AlertDialog>
		</>
	);
}

/**
 * From-repository install: a repo URL + optional subfolder + ref, a Resolve
 * action that previews via `previewSolutionFromRepo`, the shared read-only
 * confirmation, and an Install action that installs via
 * `installSolutionFromRepo`. Same preview → confirm → install shape as the zip
 * path; the install is git-connected from birth on the server.
 */
function RepoBody({
	initialRepo,
	initialOrgId,
	lockOrganization,
	intent,
	onClose,
	onSaved,
}: {
	initialRepo: RepoPrefill | null;
	initialOrgId: string | null | undefined;
	lockOrganization: boolean;
	intent: CreateSolutionIntent;
	onClose: () => void;
	onSaved: (solution: Solution) => void;
}) {
	const session = useInstallSession();
	const queryClient = useQueryClient();

	const [repoUrl, setRepoUrl] = useState(initialRepo?.url ?? "");
	const [orgId, setOrgId] = useState<string | null | undefined>(initialOrgId);
	const [gitSourceId, setGitSourceId] = useState<string | null>(null);
	const [subpath, setSubpath] = useState(initialRepo?.subpath ?? "");
	const [gitRef, setGitRef] = useState(initialRepo?.ref ?? "");
	const [gitTracking, setGitTracking] = useState<GitTracking>(
		initialRepo?.ref ? "ref" : "branch",
	);
	const [gitAutoDeploy, setGitAutoDeploy] = useState<GitAutoDeploy>("off");
	const [webhookEnabled, setWebhookEnabled] = useState(false);
	const [allowSdkAccess, setAllowSdkAccess] = useState(true);
	const [preview, setPreview] = useState<SolutionInstallPreview | null>(null);
	const [previewError, setPreviewError] = useState<string | null>(null);
	const [installError, setInstallError] = useState<string | null>(null);

	// Editing any repo field invalidates a resolved preview — re-resolve before
	// installing into a stale plan.
	function clearPreview() {
		setPreview(null);
		setPreviewError(null);
		setInstallError(null);
	}

	function buildBody(includeSdkAccess = false): SolutionRepoPreviewRequest {
		const body: SolutionRepoPreviewRequest = {
			repo_url: repoUrl.trim(),
			...(orgId !== undefined ? { organization_id: orgId } : {}),
		};
		if (gitSourceId !== null) body.git_source_id = gitSourceId;
		const sub = subpath.trim();
		const ref = gitRef.trim();
		if (sub) body.repo_subpath = sub;
		body.git_tracking = gitTracking;
		body.git_ref = gitTracking === "latest_release" ? null : ref || null;
		body.git_auto_deploy = gitTracking === "ref" ? "off" : gitAutoDeploy;
		if (includeSdkAccess) body.allow_sdk_access = allowSdkAccess;
		return body;
	}

	const previewMutation = useMutation({
		mutationFn: () => previewSolutionFromRepo(buildBody()),
		onSuccess: (data) => {
			setPreview(data);
			setPreviewError(null);
		},
		onError: (err: unknown) => {
			setPreview(null);
			setPreviewError(
				err instanceof Error
					? err.message
					: "Failed to resolve repository",
			);
		},
	});

	const installMutation = useMutation({
		onSettled: session.finish,
		onMutate: () => setInstallError(null),
		mutationFn: () => installSolutionFromRepo(buildBody(true)),
		onSuccess: (created) => {
			queryClient.invalidateQueries({ queryKey: ["solutions"] });
			toast.success(
				preview?.existing_install
					? `Upgraded ${created.name}`
					: `Installed ${created.name}`,
			);
			onSaved(created);
		},
		onError: (err: unknown) => {
			if (err instanceof SolutionPermissionError) {
				setPreview((current) => current && { ...current, missing_permissions: err.missing });
				return;
			}
			setInstallError(
				err instanceof Error
					? err.message
					: "Failed to install from repository",
			);
		},
	});

	const missingPermissions = preview?.missing_permissions ?? [];
	const permissionsBlocked = missingPermissions.length > 0;
	const isUpgrade = (preview?.existing_install ?? null) !== null;
	const canResolve =
		repoUrl.trim() !== "" &&
		(gitTracking !== "ref" || gitRef.trim() !== "");

	return (
		<>
			<DialogHeader>
				<DialogTitle>
					{isUpgrade && preview?.existing_install
						? `Upgrade ${preview.existing_install.name} v${preview.existing_install.version ?? "?"} → v${preview?.version ?? "?"}`
						: intent === "reactivate"
							? "Reactivate From Repository"
							: intent === "update"
								? "Update From Repository"
								: "Install From a Repository"}
				</DialogTitle>
				<DialogDescription>
					Choose a repository and version to preview the Solution.
				</DialogDescription>
			</DialogHeader>

			<div className="space-y-5">
				{!lockOrganization && (
					<div className="space-y-1.5">
						<Label htmlFor="install-organization">
							Install For
						</Label>
						<OrganizationSelect
							id="install-organization"
							aria-label="Install Organization"
							placeholder="Your Organization"
							value={orgId}
							disabled={previewMutation.isPending}
							onChange={(value) => {
								setOrgId(value ?? null);
								clearPreview();
							}}
							showGlobal
						/>
					</div>
				)}
				<SdkAccessToggle
					id="install-repo-sdk-access"
					checked={allowSdkAccess}
					onCheckedChange={setAllowSdkAccess}
				/>
				<SolutionGitSourcePicker
					organizationId={orgId}
					sourceId={gitSourceId}
					repoUrl={repoUrl}
					onChange={(id, url, branch, sourceWebhookEnabled) => {
						setGitSourceId(id);
						if (url !== undefined) setRepoUrl(url);
						setGitAutoDeploy("off");
						setGitRef(
							gitTracking === "branch" ? (branch ?? "") : "",
						);
						if (sourceWebhookEnabled !== undefined)
							setWebhookEnabled(sourceWebhookEnabled);
						clearPreview();
					}}
					disabled={
						previewMutation.isPending || installMutation.isPending
					}
					onWebhookEnabledChange={setWebhookEnabled}
				/>
				<div className="space-y-3">
					{gitSourceId === null && (
						<div className="space-y-1.5">
							<Label htmlFor="repo-url">
								Repository URL
								<span
									className="ml-1 text-destructive"
									aria-hidden
								>
									*
								</span>
							</Label>
							<Input
								disabled={previewMutation.isPending}
								id="repo-url"
								data-testid="repo-url"
								value={repoUrl}
								placeholder="https://github.com/org/repo"
								onChange={(e) => {
									setRepoUrl(e.target.value);
									clearPreview();
								}}
							/>
						</div>
					)}
					<div className="space-y-3">
						<div className="space-y-1.5">
							<Label htmlFor="repo-subpath">Subfolder</Label>
							<Input
								disabled={previewMutation.isPending}
								id="repo-subpath"
								data-testid="repo-subpath"
								value={subpath ?? ""}
								placeholder="microsoft-csp"
								onChange={(e) => {
									setSubpath(e.target.value);
									clearPreview();
								}}
							/>
						</div>
					</div>
					<SolutionGitReferencePicker
						repoUrl={repoUrl}
						organizationId={orgId}
						sourceId={gitSourceId}
						gitRef={gitRef}
						gitTracking={gitTracking}
						gitAutoDeploy={gitAutoDeploy}
						webhookEnabled={webhookEnabled}
						inputTestId="repo-ref"
						disabled={previewMutation.isPending}
						onChange={(value) => {
							setGitRef(value);
							clearPreview();
						}}
						onTrackingChange={(value) => {
							setGitTracking(value);
							clearPreview();
						}}
						onAutoDeployChange={(value) => {
							setGitAutoDeploy(value);
							clearPreview();
						}}
					/>
				</div>

				{previewMutation.isPending ? (
					<div className="flex items-center gap-2 py-4 text-muted-foreground">
						<Loader2 className="h-4 w-4 animate-spin motion-reduce:animate-none" />
						Loading preview…
					</div>
				) : previewError ? (
					<div data-testid="repo-preview-error">
						<InstallFailure message={previewError} />
					</div>
				) : preview ? (
					<>
						<PreviewConfirmation
							preview={preview}
							configMode="declare"
						/>
						{installError && (
							<InstallFailure message={installError} />
						)}
					</>
				) : null}
			</div>

			{permissionsBlocked && <SolutionPermissionFailure missing={missingPermissions} />}
			<DialogFooter>
				<Button
					variant="outline"
					onClick={onClose}
					disabled={installMutation.isPending}
				>
					Cancel
				</Button>
				{!preview || permissionsBlocked ? (
					<Button
						type="button"
						data-testid="resolve-repo"
						disabled={!canResolve || previewMutation.isPending}
						onClick={() => previewMutation.mutate()}
					>
						{previewMutation.isPending && (
							<Loader2 className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none" />
						)}
						{permissionsBlocked ? "Check Again" : "Preview Solution"}
					</Button>
				) : (
					<Button
						data-testid="confirm-install-repo"
						onClick={() => session.run(() => installMutation.mutate())}
						disabled={previewMutation.isPending || installMutation.isPending}
					>
						{installMutation.isPending && (
							<Loader2 className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none" />
						)}
						{isUpgrade ? "Upgrade" : "Install"}
					</Button>
				)}
			</DialogFooter>
		</>
	);
}

function EditBody({
	solution,
	onClose,
	onSaved,
}: {
	solution: Solution;
	onClose: () => void;
	onSaved: (solution: Solution) => void;
}) {
	const savingRef = useRef(false);
	const [name, setName] = useState(solution.name);
	const [orgId, setOrgId] = useState<string | null>(
		solution.organization_id ?? null,
	);
	const [allowOutboundAccess, setAllowOutboundAccess] = useState(
		// Deprecated global_repo_access still read during the transition.
		solution.allow_outbound_access ?? solution.global_repo_access,
	);
	const [allowInboundAccess, setAllowInboundAccess] = useState(
		solution.allow_inbound_access ?? true,
	);
	const [allowSdkAccess, setAllowSdkAccess] = useState(
		solution.allow_sdk_access ?? true,
	);
	const [gitRepoUrl, setGitRepoUrl] = useState(solution.git_repo_url ?? "");
	const [gitSourceId, setGitSourceId] = useState<string | null>(
		solution.git_source_id ?? null,
	);
	const [gitSubpath, setGitSubpath] = useState(solution.repo_subpath ?? "");
	const [gitRef, setGitRef] = useState(solution.git_ref ?? "");
	const initialGitTracking: GitTracking = solution.git_connected
		? (solution.git_tracking ?? (solution.git_ref ? "ref" : "branch"))
		: "branch";
	const [gitTracking, setGitTracking] =
		useState<GitTracking>(initialGitTracking);
	const initialGitAutoDeploy: GitAutoDeploy =
		solution.git_auto_deploy ?? "off";
	const [gitAutoDeploy, setGitAutoDeploy] =
		useState<GitAutoDeploy>(initialGitAutoDeploy);
	const [webhookEnabled, setWebhookEnabled] = useState(false);
	// Explicit connection intent. Seeded from the install's current state; the
	// Disconnect action flips it off (and clears the URL/subpath/ref), and
	// typing a URL back in flips it on. A connected install with an edited URL
	// is a "reconnect" — the same save, no separate control.
	const [connected, setConnected] = useState(solution.git_connected);
	const [gitConnectConfirmOpen, setGitConnectConfirmOpen] = useState(false);

	const outboundInitial =
		solution.allow_outbound_access ?? solution.global_repo_access;
	const inboundInitial = solution.allow_inbound_access ?? true;
	const sdkInitial = solution.allow_sdk_access ?? true;

	function gitConnectionDraft() {
		const trimmedUrl = gitRepoUrl.trim();
		const nextConnected = connected && trimmedUrl !== "";
		return {
			nextConnected,
			nextUrl: nextConnected ? trimmedUrl : null,
			nextSubpath: nextConnected
				? gitSubpath.trim() === ""
					? null
					: gitSubpath.trim()
				: null,
			nextRef:
				nextConnected && gitTracking !== "latest_release"
					? gitRef.trim() === ""
						? null
						: gitRef.trim()
					: null,
			nextTracking: gitTracking,
			nextAutoDeploy:
				nextConnected && gitTracking !== "ref" ? gitAutoDeploy : "off",
		};
	}

	const saveMut = useMutation({
		mutationFn: () => {
			const update: SolutionUpdate = {};
			if (name !== solution.name) update.name = name;
			if (orgId !== (solution.organization_id ?? null))
				update.organization_id = orgId;
			if (allowOutboundAccess !== outboundInitial)
				update.allow_outbound_access = allowOutboundAccess;
			if (allowInboundAccess !== inboundInitial)
				update.allow_inbound_access = allowInboundAccess;
			if (allowSdkAccess !== sdkInitial)
				update.allow_sdk_access = allowSdkAccess;

			// Connect when there's a URL and the user hasn't disconnected;
			// disconnect otherwise. A disconnected install clears its repo coords.
			const {
				nextConnected,
				nextUrl,
				nextSubpath,
				nextRef,
				nextTracking,
				nextAutoDeploy,
			} = gitConnectionDraft();
			const enablingGitConnection =
				nextConnected && !solution.git_connected;

			if (nextConnected !== solution.git_connected)
				update.git_connected = nextConnected;
			if (nextUrl !== (solution.git_repo_url ?? null))
				update.git_repo_url = nextUrl;
			if (gitSourceId !== (solution.git_source_id ?? null))
				update.git_source_id = gitSourceId;
			if (
				enablingGitConnection ||
				nextSubpath !== (solution.repo_subpath ?? null)
			)
				update.repo_subpath = nextSubpath;
			if (enablingGitConnection || nextRef !== (solution.git_ref ?? null))
				update.git_ref = nextRef;
			if (enablingGitConnection || nextTracking !== initialGitTracking)
				update.git_tracking = nextTracking;
			if (
				enablingGitConnection ||
				nextAutoDeploy !== initialGitAutoDeploy
			)
				update.git_auto_deploy = nextAutoDeploy;

			return updateSolution(solution.id, update);
		},
		onSuccess: (updated) => {
			setGitConnectConfirmOpen(false);
			toast.success("Solution updated");
			onSaved(updated);
		},
		onSettled: () => {
			savingRef.current = false;
		},
	});

	const gitConnectionPreview = useQuery({
		queryKey: [
			"solution-git-connect-preview",
			solution.id,
			gitSourceId,
			orgId,
			gitRepoUrl,
			gitSubpath,
			gitRef,
			gitTracking,
			gitAutoDeploy,
		],
		enabled: gitConnectConfirmOpen,
		queryFn: () => {
			const {
				nextUrl,
				nextSubpath,
				nextRef,
				nextTracking,
				nextAutoDeploy,
			} = gitConnectionDraft();
			return previewSolutionFromRepo({
				repo_url: nextUrl ?? "",
				repo_subpath: nextSubpath,
				git_ref: nextRef,
				git_tracking: nextTracking,
				git_auto_deploy: nextAutoDeploy,
				organization_id: orgId,
				git_source_id: gitSourceId,
			});
		},
	});

	function submitEdit() {
		if (savingRef.current) return;
		const { nextConnected } = gitConnectionDraft();
		if (nextConnected && !solution.git_connected) {
			setGitConnectConfirmOpen(true);
			return;
		}
		savingRef.current = true;
		saveMut.mutate();
	}

	return (
		<Dialog
			open
			onOpenChange={(open) => {
				if (!open && !savingRef.current) onClose();
			}}
		>
			<DialogContent
				data-testid="solution-dialog"
				className="flex max-h-[90dvh] flex-col gap-0 overflow-hidden p-0"
			>
				<form
					className="flex max-h-[90dvh] min-h-0 flex-1 flex-col overflow-hidden"
					onSubmit={(event) => {
						event.preventDefault();
						submitEdit();
					}}
				>
					<DialogHeader className="shrink-0 border-b p-5 pr-16! text-left">
						<DialogTitle>Edit Solution</DialogTitle>
						<DialogDescription>
							Update install-local settings. Portable content
							(workflows, apps, forms, etc.) is owned by the
							bundle and is read-only.
						</DialogDescription>
					</DialogHeader>

					<div className="min-h-0 overflow-y-auto">
						<fieldset
							disabled={saveMut.isPending}
							onClickCapture={(event) => {
								if (savingRef.current) {
									event.preventDefault();
									event.stopPropagation();
								}
							}}
							className="min-w-0 space-y-4 border-0 p-5"
						>
							<div className="space-y-2">
								<Label>Organization</Label>
								<OrganizationSelect
									aria-label="Solution organization"
									value={orgId}
									onChange={(value) =>
										setOrgId(value ?? null)
									}
									showGlobal
								/>
							</div>

							<div className="space-y-1.5">
								<Label htmlFor="edit-name">Name</Label>
								<Input
									id="edit-name"
									value={name}
									onChange={(e) => setName(e.target.value)}
								/>
							</div>

							<div className="flex items-center justify-between gap-3 rounded-[var(--bf-radius-surface)] border p-3">
								<div className="space-y-0.5">
									<Label htmlFor="edit-outbound-access">
										Allow outbound access
									</Label>
									<p className="text-xs text-muted-foreground">
										Allow shared module imports and read
										fallback to loose org/global workflows,
										tables, and files.
									</p>
								</div>
								<Switch
									id="edit-outbound-access"
									checked={allowOutboundAccess}
									onCheckedChange={setAllowOutboundAccess}
								/>
							</div>

							<SdkAccessToggle
								id="edit-sdk-access"
								checked={allowSdkAccess}
								onCheckedChange={setAllowSdkAccess}
							/>

							<div className="flex items-center justify-between gap-3 rounded-[var(--bf-radius-surface)] border p-3">
								<div className="space-y-0.5">
									<Label htmlFor="edit-inbound-access">
										Allow inbound access
									</Label>
									<p className="text-xs text-muted-foreground">
										Allow other solutions and workflows to
										call this install&apos;s workflows,
										tables, and files. Off means only this
										install&apos;s own calls resolve.
									</p>
								</div>
								<Switch
									id="edit-inbound-access"
									checked={allowInboundAccess}
									onCheckedChange={setAllowInboundAccess}
								/>
							</div>

							<SolutionGitSection
								organizationId={orgId}
								sourceId={gitSourceId}
								onSourceIdChange={setGitSourceId}
								slug={solution.slug}
								connected={
									connected && gitRepoUrl.trim() !== ""
								}
								repoUrl={gitRepoUrl}
								subpath={gitSubpath}
								gitRef={gitRef}
								gitTracking={gitTracking}
								gitAutoDeploy={gitAutoDeploy}
								webhookEnabled={webhookEnabled}
								legacyRef={solution.git_tracking === "ref"}
								onTrackingChange={setGitTracking}
								onAutoDeployChange={setGitAutoDeploy}
								onRepoUrlChange={(url) => {
									setGitRepoUrl(url);
									// Typing a URL on a disconnected install re-arms the connection.
									if (url.trim() !== "") setConnected(true);
								}}
								onSubpathChange={setGitSubpath}
								onRefChange={setGitRef}
								onWebhookEnabledChange={setWebhookEnabled}
								onDisconnect={() => {
									setGitSourceId(null);
									setConnected(false);
									setGitRepoUrl("");
									setGitSubpath("");
									setGitRef("");
									setGitAutoDeploy("off");
								}}
							/>
							{saveMut.isError && (
								<p
									role="alert"
									className="text-sm text-destructive"
								>
									Couldn't save the solution. Your changes are
									ready to retry.
								</p>
							)}
							{saveMut.isPending && (
								<p role="status" className="sr-only">
									Saving solution changes…
								</p>
							)}
						</fieldset>
					</div>
					<DialogFooter className="shrink-0 border-t p-5">
						<Button
							type="button"
							variant="outline"
							className="min-h-11"
							disabled={saveMut.isPending}
							onClick={onClose}
						>
							Cancel
						</Button>
						<Button
							type="submit"
							className="min-h-11"
							disabled={saveMut.isPending}
						>
							{saveMut.isPending && (
								<Loader2
									aria-hidden="true"
									className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none"
								/>
							)}
							{saveMut.isPending
								? "Saving…"
								: saveMut.isError
									? "Retry save"
									: "Save changes"}
						</Button>
					</DialogFooter>
				</form>
				<GitConnectionConfirmDialog
					open={gitConnectConfirmOpen}
					solutionSlug={solution.slug ?? solution.name}
					preview={gitConnectionPreview.data}
					loading={gitConnectionPreview.isLoading}
					retrying={gitConnectionPreview.isFetching}
					previewError={gitConnectionPreview.isError}
					onRetryPreview={() => void gitConnectionPreview.refetch()}
					onClose={() => setGitConnectConfirmOpen(false)}
					onConfirm={() => {
						if (savingRef.current) return;
						savingRef.current = true;
						saveMut.mutate();
					}}
					pending={saveMut.isPending}
				/>
			</DialogContent>
		</Dialog>
	);
}
