import { useState, type FormEvent } from "react";
import {
	Building2,
	Globe,
	KeyRound,
	Link as LinkIcon,
	Pencil,
	Plus,
	Trash2,
} from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { OrganizationSelect } from "@/components/forms/OrganizationSelect";
import { Badge } from "@/components/ui/badge";
import {
	Collapsible,
	CollapsibleContent,
	CollapsibleTrigger,
} from "@/components/ui/collapsible";
import { EmptyState } from "@/components/ui/empty-state";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
	CardTitle,
} from "@/components/ui/card";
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
	AlertDialogAction,
	AlertDialogCancel,
	AlertDialogContent,
	AlertDialogDescription,
	AlertDialogFooter,
	AlertDialogHeader,
	AlertDialogTitle,
	AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import { notifyWorkloadIdentitiesChanged } from "@/hooks/useWorkloadIdentityChanges";
import { useOrganizationName } from "@/hooks/useOrganizationName";
import { useOrganizations } from "@/hooks/useOrganizations";
import { $api } from "@/lib/api-client";
import { getErrorMessage } from "@/lib/api-error";
import { GLOBAL_TARGET } from "@/lib/authorization";
import type { components } from "@/lib/v1";
import { useAuthorization } from "@/services/authorization";

import { SettingsReadError } from "./SettingsReadError";

const PATH = "/api/admin/workload-identities";

type IdentityKind = "integration" | "mcp";

type QuickAdd = {
	kind?: IdentityKind;
	organizationId?: string;
	resourceUrl?: string;
	tokenEndpoint?: string;
	scope?: string;
};

type MountedIdentityCandidate =
	components["schemas"]["MountedWorkloadIdentity"];
type WorkloadIdentity = components["schemas"]["WorkloadIdentityPublic"];

function dependencyCount(identity: WorkloadIdentity) {
	return (
		(identity.dependencies?.integration_connections ?? 0) +
		(identity.dependencies?.mcp_connections ?? 0)
	);
}

function AllowedUseFields({
	idPrefix,
	kind,
	onKindChange,
	organization,
	onOrganizationChange,
	resourceUrl,
	onResourceUrlChange,
	locked = false,
	disabled = false,
}: {
	idPrefix: string;
	kind: IdentityKind;
	onKindChange: (kind: IdentityKind) => void;
	organization: string;
	onOrganizationChange: (organization: string) => void;
	resourceUrl: string;
	onResourceUrlChange: (resourceUrl: string) => void;
	locked?: boolean;
	disabled?: boolean;
}) {
	const kindId = `${idPrefix}-allowed-use`;
	return (
		<>
			<div className="space-y-2">
				<Label htmlFor={kindId}>Allowed Use</Label>
				{locked ? (
					<Input
						id={kindId}
						readOnly
						value={
							kind === "integration"
								? "Global Integrations"
								: "MCP for an Organization"
						}
					/>
				) : (
					<Select
						value={kind}
						disabled={disabled}
						onValueChange={onKindChange}
					>
						<SelectTrigger id={kindId}>
							<SelectValue />
						</SelectTrigger>
						<SelectContent>
							<SelectItem value="integration">
								Global Integrations
							</SelectItem>
							<SelectItem value="mcp">
								MCP for an Organization
							</SelectItem>
						</SelectContent>
					</Select>
				)}
				<p className="text-sm text-muted-foreground">
					{locked
						? "Set by the connection that opened this form."
						: "Choose one connection type for this identity."}
				</p>
			</div>
			{kind === "mcp" && (
				<>
					<div className="space-y-2">
						<Label htmlFor={`${idPrefix}-organization`}>
							Organization
						</Label>
						<OrganizationSelect
							id={`${idPrefix}-organization`}
							label="Organization"
							value={organization || undefined}
							onChange={(value) =>
								onOrganizationChange(value ?? "")
							}
							showGlobal={false}
							disabled={disabled || locked}
						/>
					</div>
					<div className="space-y-2">
						<Label htmlFor={`${idPrefix}-resource`}>
							MCP Endpoint
						</Label>
						<Input
							id={`${idPrefix}-resource`}
							type="url"
							required
							value={resourceUrl}
							readOnly={locked}
							disabled={disabled}
							onChange={(event) =>
								onResourceUrlChange(event.target.value)
							}
						/>
					</div>
				</>
			)}
		</>
	);
}

function AddIdentityDialog({
	quickAdd,
	onClose,
}: {
	quickAdd?: QuickAdd;
	onClose: () => void;
}) {
	const queryClient = useQueryClient();
	const discovered = $api.useQuery(
		"get",
		"/api/admin/workload-identities/discover",
	);
	const create = $api.useMutation("post", PATH);
	const [file, setFile] = useState("");
	const [name, setName] = useState("");
	const [clientId, setClientId] = useState<string>();
	const [tokenEndpoint, setTokenEndpoint] = useState<string | undefined>(
		quickAdd?.tokenEndpoint,
	);
	const [scope, setScope] = useState(quickAdd?.scope ?? "");
	const [kind, setKind] = useState<IdentityKind>(
		quickAdd?.kind ?? "integration",
	);
	const [organization, setOrganization] = useState(
		quickAdd?.organizationId ?? "",
	);
	const [resourceUrl, setResourceUrl] = useState(quickAdd?.resourceUrl ?? "");
	const candidates = (discovered.data ?? []) as MountedIdentityCandidate[];
	const allowedUseLocked = quickAdd?.kind !== undefined;
	const providerValuesLocked = allowedUseLocked && kind === "mcp";
	const selected = file
		? candidates.find((candidate) => candidate.file === file)
		: candidates.length === 1
			? candidates[0]
			: undefined;
	const effectiveClientId = clientId ?? selected?.client_id_hint ?? "";
	const effectiveTokenEndpoint =
		tokenEndpoint ?? selected?.token_endpoint_hint ?? "";

	function selectToken(path: string) {
		setFile(path);
		setClientId(undefined);
		setTokenEndpoint(quickAdd?.tokenEndpoint);
	}

	async function submit(event: FormEvent<HTMLFormElement>) {
		event.preventDefault();
		if (!selected || (kind === "mcp" && !organization)) return;
		try {
			await create.mutateAsync({
				body: {
					name,
					file: selected.file,
					client_id: effectiveClientId,
					token_endpoint: effectiveTokenEndpoint,
					scope: scope.trim().replace(/\s+/g, " "),
					resource_url: kind === "mcp" ? resourceUrl : null,
					allowed_targets: [
						{
							kind,
							organization_id:
								kind === "mcp" ? organization : "GLOBAL",
						},
					],
				},
			});
			notifyWorkloadIdentitiesChanged();
			await queryClient.invalidateQueries({ queryKey: ["get", PATH] });
			onClose();
		} catch {
			// The mutation retains the error and all form inputs for retry.
		}
	}

	return (
		<Dialog
			open
			onOpenChange={(open) => {
				if (!open && !create.isPending) onClose();
			}}
		>
			<DialogContent className="max-h-[calc(100dvh-2rem)] grid-rows-[auto_minmax(0,1fr)]">
				<DialogHeader>
					<DialogTitle>Add Workload Identity</DialogTitle>
					<DialogDescription>
						Choose a JWT mounted on the API. Bifrost will send it to
						the token endpoint you approve.
					</DialogDescription>
				</DialogHeader>
				<form onSubmit={submit} className="flex min-h-0 flex-col gap-4">
					<div className="min-h-0 space-y-4 overflow-y-auto">
						<div className="space-y-2">
							<Label htmlFor="workload-token">Mounted JWT</Label>
							<Select
								value={selected?.file}
								onValueChange={selectToken}
								disabled={
									!candidates.length || create.isPending
								}
							>
								<SelectTrigger
									id="workload-token"
									className="w-full"
								>
									<SelectValue
										placeholder={
											discovered.isPending
												? "Looking for mounted JWTs…"
												: "Select a mounted JWT"
										}
									/>
								</SelectTrigger>
								<SelectContent>
									{candidates.map((candidate) => (
										<SelectItem
											key={candidate.file}
											value={candidate.file}
										>
											{candidate.file}
										</SelectItem>
									))}
								</SelectContent>
							</Select>
							{discovered.isError && (
								<Alert variant="destructive">
									<AlertDescription>
										Could not check the API mount.
									</AlertDescription>
								</Alert>
							)}
							{discovered.isSuccess && !candidates.length && (
								<p className="text-sm text-muted-foreground">
									No JWTs found. Mount a projected token on
									the API, then check again.
								</p>
							)}
							{(discovered.isError || discovered.isSuccess) && (
								<Button
									type="button"
									variant="outline"
									onClick={() => {
										selectToken("");
										void discovered.refetch();
									}}
								>
									{candidates.length
										? "Rescan Mounted JWTs"
										: "Check Again"}
								</Button>
							)}
							{selected?.subject && (
								<p className="break-all text-sm text-muted-foreground">
									Subject {selected.subject}
								</p>
							)}
							{selected?.issuer && (
								<p className="break-all text-sm text-muted-foreground">
									Issuer {selected.issuer}
								</p>
							)}
							{selected && !selected.audience && (
								<p className="text-sm text-muted-foreground">
									Audience unverified. Confirm this mounted
									JWT is accepted by the token provider before
									saving.
								</p>
							)}
						</div>
						{selected && (
							<fieldset
								className="space-y-4"
								disabled={create.isPending}
							>
								<div className="space-y-2">
									<Label htmlFor="workload-name">Name</Label>
									<Input
										id="workload-name"
										maxLength={128}
										required
										value={name}
										onChange={(event) =>
											setName(event.target.value)
										}
									/>
								</div>
								<div className="space-y-2">
									<Label htmlFor="workload-client">
										Client ID
									</Label>
									<Input
										id="workload-client"
										required
										value={effectiveClientId}
										onChange={(event) =>
											setClientId(event.target.value)
										}
									/>
								</div>
								<div className="space-y-2">
									<Label htmlFor="workload-scopes">
										Scopes
									</Label>
									<Textarea
										id="workload-scopes"
										rows={2}
										value={scope}
										readOnly={providerValuesLocked}
										onChange={(event) =>
											setScope(event.target.value)
										}
									/>
								</div>
								<div className="space-y-2">
									<Label htmlFor="workload-endpoint">
										Token Endpoint
									</Label>
									<Input
										id="workload-endpoint"
										type="url"
										required
										value={effectiveTokenEndpoint}
										readOnly={providerValuesLocked}
										onChange={(event) =>
											setTokenEndpoint(event.target.value)
										}
									/>
								</div>
								<AllowedUseFields
									idPrefix="workload"
									kind={kind}
									onKindChange={setKind}
									organization={organization}
									onOrganizationChange={setOrganization}
									resourceUrl={resourceUrl}
									onResourceUrlChange={setResourceUrl}
									locked={allowedUseLocked}
									disabled={create.isPending}
								/>
							</fieldset>
						)}
						{create.isError && (
							<Alert variant="destructive">
								<AlertDescription>
									{getErrorMessage(
										create.error,
										"Could not add the workload identity.",
									)}
								</AlertDescription>
							</Alert>
						)}
					</div>
					<DialogFooter>
						<Button
							type="button"
							variant="outline"
							onClick={onClose}
							disabled={create.isPending}
						>
							Cancel
						</Button>
						<Button
							type="submit"
							disabled={
								create.isPending ||
								!selected ||
								(kind === "mcp" && !organization)
							}
						>
							{create.isPending
								? "Adding Identity…"
								: "Add Identity"}
						</Button>
					</DialogFooter>
				</form>
			</DialogContent>
		</Dialog>
	);
}

function EditIdentityDialog({
	identity,
	onClose,
}: {
	identity: WorkloadIdentity;
	onClose: () => void;
}) {
	const queryClient = useQueryClient();
	const [name, setName] = useState(identity.name);
	const [file, setFile] = useState(identity.file);
	const [clientId, setClientId] = useState(identity.client_id);
	const [tokenEndpoint, setTokenEndpoint] = useState(identity.token_endpoint);
	const [scope, setScope] = useState(identity.scope);
	const [resourceUrl, setResourceUrl] = useState(identity.resource_url ?? "");
	const initialTarget = identity.allowed_targets[0];
	const [kind, setKind] = useState<IdentityKind>(
		initialTarget?.kind ?? "integration",
	);
	const [organization, setOrganization] = useState(
		initialTarget?.kind === "mcp" ? initialTarget.organization_id : "",
	);
	const update = $api.useMutation(
		"patch",
		"/api/admin/workload-identities/{source_id}",
	);
	const hasDependencies = dependencyCount(identity) > 0;

	async function submit(event: FormEvent<HTMLFormElement>) {
		event.preventDefault();
		try {
			await update.mutateAsync({
				params: { path: { source_id: identity.id } },
				body: hasDependencies
					? { name }
					: {
							name,
							file,
							client_id: clientId,
							token_endpoint: tokenEndpoint,
							scope: scope.trim().replace(/\s+/g, " "),
							resource_url: kind === "mcp" ? resourceUrl : null,
							allowed_targets:
								kind === initialTarget?.kind &&
								organization ===
									(initialTarget.kind === "mcp"
										? initialTarget.organization_id
										: "")
									? identity.allowed_targets
									: [
											{
												kind,
												organization_id:
													kind === "mcp"
														? organization
														: "GLOBAL",
											},
										],
						},
			});
			notifyWorkloadIdentitiesChanged();
			await queryClient.invalidateQueries({ queryKey: ["get", PATH] });
			onClose();
		} catch {
			// The mutation retains the error and the draft for retry.
		}
	}

	return (
		<Dialog
			open
			onOpenChange={(open) => !open && !update.isPending && onClose()}
		>
			<DialogContent className="max-h-[calc(100dvh-2rem)] grid-rows-[auto_minmax(0,1fr)]">
				<DialogHeader>
					<DialogTitle>Edit Workload Identity</DialogTitle>
					<DialogDescription>
						Update where this mounted JWT can be exchanged.
					</DialogDescription>
				</DialogHeader>
				<form onSubmit={submit} className="flex min-h-0 flex-col gap-4">
					<div className="min-h-0 space-y-4 overflow-y-auto">
						{hasDependencies && (
							<Alert>
								<AlertDescription>
									This identity is used by{" "}
									{dependencyCount(identity)} connection
									{dependencyCount(identity) === 1 ? "" : "s"}
									. Only its name can be changed until those
									connections are updated.
								</AlertDescription>
							</Alert>
						)}
						<fieldset
							className="space-y-4"
							disabled={update.isPending}
						>
							<div className="space-y-2">
								<Label htmlFor="edit-workload-name">Name</Label>
								<Input
									id="edit-workload-name"
									required
									maxLength={128}
									value={name}
									onChange={(event) =>
										setName(event.target.value)
									}
								/>
							</div>
							<div className="space-y-2">
								<Label htmlFor="edit-workload-token">
									Mounted JWT
								</Label>
								<Input
									id="edit-workload-token"
									required
									value={file}
									disabled={hasDependencies}
									onChange={(event) =>
										setFile(event.target.value)
									}
								/>
							</div>
							<div className="space-y-2">
								<Label htmlFor="edit-workload-client">
									Client ID
								</Label>
								<Input
									id="edit-workload-client"
									required
									value={clientId}
									disabled={hasDependencies}
									onChange={(event) =>
										setClientId(event.target.value)
									}
								/>
							</div>
							<div className="space-y-2">
								<Label htmlFor="edit-workload-scopes">
									Scopes
								</Label>
								<Textarea
									id="edit-workload-scopes"
									rows={2}
									value={scope}
									disabled={hasDependencies}
									onChange={(event) =>
										setScope(event.target.value)
									}
								/>
							</div>
							<div className="space-y-2">
								<Label htmlFor="edit-workload-endpoint">
									Token Endpoint
								</Label>
								<Input
									id="edit-workload-endpoint"
									type="url"
									required
									value={tokenEndpoint}
									disabled={hasDependencies}
									onChange={(event) =>
										setTokenEndpoint(event.target.value)
									}
								/>
							</div>
							<AllowedUseFields
								idPrefix="edit-workload"
								kind={kind}
								onKindChange={setKind}
								organization={organization}
								onOrganizationChange={setOrganization}
								resourceUrl={resourceUrl}
								onResourceUrlChange={setResourceUrl}
								disabled={hasDependencies || update.isPending}
							/>
						</fieldset>
						{update.isError && (
							<Alert variant="destructive">
								<AlertDescription>
									{getErrorMessage(
										update.error,
										"Could not update the workload identity.",
									)}
								</AlertDescription>
							</Alert>
						)}
					</div>
					<DialogFooter>
						<Button
							type="button"
							variant="outline"
							disabled={update.isPending}
							onClick={onClose}
						>
							Cancel
						</Button>
						<Button
							type="submit"
							disabled={
								update.isPending ||
								(kind === "mcp" && !organization)
							}
						>
							{update.isPending ? "Saving…" : "Save Changes"}
						</Button>
					</DialogFooter>
				</form>
			</DialogContent>
		</Dialog>
	);
}

function IdentityActions({ identity }: { identity: WorkloadIdentity }) {
	const queryClient = useQueryClient();
	const [editing, setEditing] = useState(false);
	const [removeOpen, setRemoveOpen] = useState(false);
	const removeMutation = $api.useMutation(
		"delete",
		"/api/admin/workload-identities/{source_id}",
	);
	const hasDependencies = dependencyCount(identity) > 0;

	async function remove() {
		try {
			await removeMutation.mutateAsync({
				params: { path: { source_id: identity.id } },
			});
			notifyWorkloadIdentitiesChanged();
			await queryClient.invalidateQueries({ queryKey: ["get", PATH] });
			setRemoveOpen(false);
		} catch {
			// The mutation retains the error and the confirmation remains open.
		}
	}

	return (
		<>
			<div className="flex flex-wrap gap-2">
				<Button
					type="button"
					size="sm"
					variant="outline"
					aria-label={`Edit ${identity.name}`}
					onClick={() => setEditing(true)}
				>
					<Pencil aria-hidden="true" /> Edit
				</Button>
				<AlertDialog
					open={removeOpen}
					onOpenChange={(open) =>
						!removeMutation.isPending && setRemoveOpen(open)
					}
				>
					<AlertDialogTrigger asChild>
						<Button
							type="button"
							size="sm"
							variant="outline"
							aria-label={`Remove ${identity.name}`}
							disabled={
								hasDependencies || removeMutation.isPending
							}
						>
							<Trash2 aria-hidden="true" /> Remove
						</Button>
					</AlertDialogTrigger>
					<AlertDialogContent>
						<AlertDialogHeader>
							<AlertDialogTitle>
								Remove Workload Identity?
							</AlertDialogTitle>
							<AlertDialogDescription>
								Bifrost will stop using{" "}
								<strong className="font-medium text-foreground">
									{identity.name}
								</strong>{" "}
								for future OAuth exchanges. This cannot be
								undone.
							</AlertDialogDescription>
						</AlertDialogHeader>
						{removeMutation.isError && (
							<p
								role="alert"
								className="text-sm text-destructive"
							>
								{getErrorMessage(
									removeMutation.error,
									"Could not remove the workload identity.",
								)}
							</p>
						)}
						<AlertDialogFooter>
							<AlertDialogCancel
								disabled={removeMutation.isPending}
							>
								Cancel
							</AlertDialogCancel>
							<AlertDialogAction
								variant="destructive"
								disabled={removeMutation.isPending}
								onClick={(event) => {
									event.preventDefault();
									void remove();
								}}
							>
								{removeMutation.isPending
									? "Removing…"
									: "Remove Identity"}
							</AlertDialogAction>
						</AlertDialogFooter>
					</AlertDialogContent>
				</AlertDialog>
			</div>
			{hasDependencies && (
				<p className="text-sm text-muted-foreground">
					Remove is unavailable while this identity has dependent
					connections.
				</p>
			)}
			{editing && (
				<EditIdentityDialog
					identity={identity}
					onClose={() => setEditing(false)}
				/>
			)}
		</>
	);
}

export function WorkloadIdentities() {
	const { canAt } = useAuthorization();
	const canManage = canAt("workloadidentities.readwrite", GLOBAL_TARGET);
	const [params, setParams] = useSearchParams();
	const identities = $api.useQuery("get", PATH, {}, { enabled: canManage });
	const identityList = identities.data as WorkloadIdentity[] | undefined;
	const hasMcpIdentity =
		identityList?.some((identity) =>
			identity.allowed_targets.some((target) => target.kind === "mcp"),
		) ?? false;
	const { data: organizations } = useOrganizations({
		enabled: hasMcpIdentity,
	});
	const getOrganizationName = useOrganizationName(organizations);
	const adding = params.get("add") === "1";
	const requestedKind = params.get("kind");
	const quickAdd: QuickAdd = {
		kind:
			requestedKind === "mcp" || requestedKind === "integration"
				? requestedKind
				: undefined,
		organizationId: params.get("organization") ?? undefined,
		resourceUrl: params.get("resourceUrl") ?? undefined,
		tokenEndpoint: params.get("tokenEndpoint") ?? undefined,
		scope: params.get("scope") ?? undefined,
	};

	if (!canManage) {
		return (
			<p>
				You need the Read and Write Workload Identities permission to
				view these settings.
			</p>
		);
	}

	return (
		<Card role="region" aria-label="Workload Identities">
			<CardHeader className="flex flex-wrap items-start justify-between gap-3">
				<div className="space-y-1">
					<CardTitle>Workload Identities</CardTitle>
					<CardDescription>
						Approve mounted JWTs for outbound OAuth connections.
					</CardDescription>
				</div>
				<Button onClick={() => setParams({ add: "1" })}>
					<Plus /> Add Identity
				</Button>
			</CardHeader>
			<CardContent className="space-y-4">
				{identities.isPending && (
					<p role="status">Loading workload identities…</p>
				)}
				{identities.isError && (
					<SettingsReadError
						resource="workload identities"
						cached={Boolean(identities.data)}
						pending={identities.isFetching}
						onRetry={() => void identities.refetch()}
					/>
				)}
				{identityList?.length === 0 && (
					<EmptyState
						icon={KeyRound}
						title="No Workload Identities"
					/>
				)}
				{identityList && identityList.length > 0 && (
					<ul className="space-y-3">
						{identityList.map((identity) => (
							<li key={identity.id}>
								<Card size="sm">
									<CardHeader className="gap-2">
										<CardTitle className="[overflow-wrap:anywhere]">
											{identity.name}
										</CardTitle>
										<div className="flex flex-wrap gap-2">
											{identity.allowed_targets.map(
												(target) => (
													<Badge
														key={`${target.kind}:${target.organization_id}`}
														variant="outline"
														className="h-auto max-w-full whitespace-normal [overflow-wrap:anywhere]"
													>
														{target.kind ===
														"integration" ? (
															<>
																<Globe aria-hidden="true" />
																Global
																Integrations
															</>
														) : (
															<>
																<Building2 aria-hidden="true" />
																MCP ·{" "}
																{getOrganizationName(
																	target.organization_id,
																)}
															</>
														)}
													</Badge>
												),
											)}
										</div>
									</CardHeader>
									<CardContent className="space-y-4">
										<dl className="space-y-2 border-t pt-3 text-sm">
											<div>
												<dt className="text-muted-foreground">
													Token Endpoint
												</dt>
												<dd className="[overflow-wrap:anywhere]">
													{identity.token_endpoint}
												</dd>
											</div>
											{identity.resource_url && (
												<div>
													<dt className="text-muted-foreground">
														MCP Endpoint
													</dt>
													<dd className="[overflow-wrap:anywhere]">
														{identity.resource_url}
													</dd>
												</div>
											)}
										</dl>
										<Collapsible>
											<CollapsibleTrigger className="text-sm text-primary hover:underline">
												Details
											</CollapsibleTrigger>
											<CollapsibleContent className="pt-3">
												<dl className="space-y-2 text-sm">
													<div>
														<dt className="text-muted-foreground">
															Mounted JWT
														</dt>
														<dd className="font-mono [overflow-wrap:anywhere]">
															{identity.file}
														</dd>
													</div>
													<div>
														<dt className="text-muted-foreground">
															Client ID
														</dt>
														<dd className="[overflow-wrap:anywhere]">
															{identity.client_id}
														</dd>
													</div>
													<div>
														<dt className="text-muted-foreground">
															Scopes
														</dt>
														<dd className="[overflow-wrap:anywhere]">
															{identity.scope ||
																"None"}
														</dd>
													</div>
													<div>
														<dt className="text-muted-foreground">
															Identity ID
														</dt>
														<dd className="font-mono [overflow-wrap:anywhere]">
															{identity.id}
														</dd>
													</div>
												</dl>
											</CollapsibleContent>
										</Collapsible>
										<div className="flex flex-wrap gap-x-4 gap-y-2 text-sm">
											{identity.dependencies?.links?.map(
												(dependency) => (
													<a
														key={`${dependency.kind}:${dependency.id}`}
														className="inline-flex items-center gap-1 text-primary hover:underline"
														href={dependency.href}
														aria-label={
															dependency.name
														}
													>
														<LinkIcon
															aria-hidden="true"
															className="size-3"
														/>
														{dependency.name}
													</a>
												),
											)}
											{dependencyCount(identity) === 0 ? (
												<span className="text-muted-foreground">
													No dependent connections
												</span>
											) : !identity.dependencies?.links
													?.length ? (
												<span className="text-muted-foreground">
													{dependencyCount(identity)}{" "}
													dependent connection
													{dependencyCount(
														identity,
													) === 1
														? ""
														: "s"}
												</span>
											) : null}
										</div>
										<IdentityActions identity={identity} />
									</CardContent>
								</Card>
							</li>
						))}
					</ul>
				)}
			</CardContent>
			{adding && (
				<AddIdentityDialog
					quickAdd={quickAdd}
					onClose={() => setParams({})}
				/>
			)}
		</Card>
	);
}
