import { useState, type FormEvent } from "react";
import { Plus } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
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
import { useOrganizations } from "@/hooks/useOrganizations";
import { $api } from "@/lib/api-client";
import { getErrorMessage } from "@/lib/api-error";
import { GLOBAL_TARGET } from "@/lib/authorization";
import { useAuthorization } from "@/services/authorization";

const PATH = "/api/admin/workload-identities";

function AddIdentityDialog({
	organizationHint,
	onClose,
}: {
	organizationHint: string;
	onClose: () => void;
}) {
	const queryClient = useQueryClient();
	const discovered = $api.useQuery(
		"get",
		"/api/admin/workload-identities/discover",
	);
	const organizations = useOrganizations();
	const create = $api.useMutation("post", PATH);
	const [file, setFile] = useState("");
	const [name, setName] = useState("");
	const [clientId, setClientId] = useState<string>();
	const [tokenEndpoint, setTokenEndpoint] = useState<string>();
	const [scope, setScope] = useState("");
	const [kind, setKind] = useState<"integration" | "mcp">(
		organizationHint ? "mcp" : "integration",
	);
	const [organization, setOrganization] = useState(organizationHint);
	const [resourceUrl, setResourceUrl] = useState("");
	const candidates = discovered.data ?? [];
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
		setTokenEndpoint(undefined);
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
				<form
					onSubmit={submit}
					className="min-h-0 space-y-4 overflow-y-auto"
				>
					<div className="space-y-2">
						<Label htmlFor="workload-token">Mounted JWT</Label>
						<Select
							value={selected?.file}
							onValueChange={selectToken}
							disabled={!candidates.length || create.isPending}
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
								No JWTs found. Mount a projected token on the
								API, then check again.
							</p>
						)}
						{(discovered.isError ||
							(discovered.isSuccess && !candidates.length)) && (
							<Button
								type="button"
								variant="outline"
								onClick={() => void discovered.refetch()}
							>
								Check Again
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
								<Label htmlFor="workload-scopes">Scopes</Label>
								<Textarea
									id="workload-scopes"
									rows={2}
									value={scope}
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
									onChange={(event) =>
										setTokenEndpoint(event.target.value)
									}
								/>
							</div>
							<div className="space-y-2">
								<Label htmlFor="workload-connection-kind">
									Connection Type
								</Label>
								<Select
									value={kind}
									onValueChange={(
										value: "integration" | "mcp",
									) => setKind(value)}
								>
									<SelectTrigger
										id="workload-connection-kind"
										aria-describedby="workload-connection-help"
									>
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
								<p
									id="workload-connection-help"
									className="text-sm text-muted-foreground"
								>
									Choose one connection type for this
									identity.
								</p>
							</div>
							{kind === "mcp" && (
								<>
									<div className="space-y-2">
										<Label htmlFor="workload-organization">
											Organization
										</Label>
										<Select
											value={organization || undefined}
											onValueChange={setOrganization}
										>
											<SelectTrigger id="workload-organization">
												<SelectValue placeholder="Select an organization" />
											</SelectTrigger>
											<SelectContent>
												{organizations.data?.map(
													(org) => (
														<SelectItem
															key={org.id}
															value={org.id}
														>
															{org.name}
														</SelectItem>
													),
												)}
											</SelectContent>
										</Select>
										{organizations.isError && (
											<p
												role="alert"
												className="text-sm text-destructive"
											>
												Could not load organizations.
											</p>
										)}
									</div>
									<div className="space-y-2">
										<Label htmlFor="workload-resource">
											MCP Endpoint
										</Label>
										<Input
											id="workload-resource"
											type="url"
											required
											value={resourceUrl}
											onChange={(event) =>
												setResourceUrl(
													event.target.value,
												)
											}
										/>
									</div>
								</>
							)}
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

export function WorkloadIdentities() {
	const { canAt } = useAuthorization();
	const canManage = canAt("workloadidentities.readwrite", GLOBAL_TARGET);
	const [params, setParams] = useSearchParams();
	const identities = $api.useQuery("get", PATH, {}, { enabled: canManage });
	const hasMcpIdentity =
		identities.data?.some((identity) =>
			identity.allowed_targets.some((target) => target.kind === "mcp"),
		) ?? false;
	const { data: organizations } = useOrganizations({
		enabled: hasMcpIdentity,
	});
	const adding = params.get("add") === "1";

	if (!canManage) {
		return (
			<p>
				You need the Read and Write Workload Identities permission to
				view these settings.
			</p>
		);
	}

	return (
		<Card>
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
			<CardContent>
				{identities.isPending && (
					<p role="status">Loading workload identities…</p>
				)}
				{identities.isError && (
					<Alert variant="destructive">
						<AlertDescription>
							Could not load workload identities.
						</AlertDescription>
					</Alert>
				)}
				{identities.data?.length === 0 && (
					<p className="text-sm text-muted-foreground">
						No workload identities have been added.
					</p>
				)}
				{identities.data && identities.data.length > 0 && (
					<ul className="divide-y">
						{identities.data.map((identity) => (
							<li key={identity.id} className="space-y-1 py-3">
								<p className="font-medium">{identity.name}</p>
								<p className="break-words text-sm text-muted-foreground">
									{identity.allowed_targets
										.map((target) =>
											target.kind === "integration"
												? "Global Integrations"
												: `MCP · ${organizations?.find((org) => org.id === target.organization_id)?.name ?? target.organization_id}`,
										)
										.join(", ")}
								</p>
								<p className="break-all text-sm text-muted-foreground">
									{identity.resource_url ??
										identity.token_endpoint}
								</p>
							</li>
						))}
					</ul>
				)}
			</CardContent>
			{adding && (
				<AddIdentityDialog
					organizationHint={params.get("organization") ?? ""}
					onClose={() => setParams({})}
				/>
			)}
		</Card>
	);
}
