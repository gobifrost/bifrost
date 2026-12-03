import { useEffect, useRef, useState } from "react";
import { AlertCircle, ChevronRight, Plus, Trash2 } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { toast } from "sonner";

import {
	AlertDialog,
	AlertDialogCancel,
	AlertDialogContent,
	AlertDialogDescription,
	AlertDialogFooter,
	AlertDialogHeader,
	AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
	Command,
	CommandEmpty,
	CommandInput,
	CommandItem,
	CommandList,
} from "@/components/ui/command";
import {
	Dialog,
	DialogClose,
	DialogContent,
	DialogDescription,
	DialogFooter,
	DialogHeader,
	DialogTitle,
	DialogTrigger,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import {
	useExcludeRole,
	useIncludeRole,
	useRoleInclusions,
	useRoles,
} from "@/hooks/useRoles";
import { getErrorMessage } from "@/lib/api-error";
import type { components } from "@/lib/v1";
import { useDialogReturnFocus } from "@/hooks/useDialogReturnFocus";

type RoleSummary = components["schemas"]["RoleSummary"];

function RoleList({
	roles,
	remove,
}: {
	roles: RoleSummary[];
	remove?: (role: RoleSummary) => void;
}) {
	return (
		<ul className="divide-y rounded-sm border bg-card lg:max-h-40 lg:overflow-auto">
			{roles.map((role) => (
				<li
					key={role.id}
					className="flex items-center justify-between gap-3 px-3 py-2"
				>
					<div className="min-w-0">
						<div className="flex flex-wrap items-center gap-2">
							<Link
								to={`/roles/${role.id}/users`}
								className="text-sm font-medium [overflow-wrap:anywhere] hover:underline"
							>
								{role.name}
							</Link>
							{role.is_builtin && (
								<Badge variant="outline">Built-in</Badge>
							)}
						</div>
						{role.description && (
							<p className="text-xs text-muted-foreground [overflow-wrap:anywhere]">
								{role.description}
							</p>
						)}
					</div>
					{remove && (
						<Button
							type="button"
							variant="ghost"
							size="icon-sm"
							className="max-sm:size-11"
							aria-label={`Remove ${role.name}`}
							onClick={() => remove(role)}
						>
							<Trash2 aria-hidden="true" />
						</Button>
					)}
				</li>
			))}
		</ul>
	);
}

function RoleRelationshipsStatus({
	inclusions,
}: {
	inclusions: ReturnType<typeof useRoleInclusions>;
}) {
	if (inclusions.isError) {
		return (
			<Alert variant={inclusions.data ? "default" : "destructive"}>
				<AlertCircle className="size-4" />
				<AlertDescription>
					<div className="flex flex-wrap items-center gap-2">
						<span>
							{inclusions.data
								? "Could not refresh role relationships. Previously loaded relationships are still shown."
								: getErrorMessage(
										inclusions.error,
										"Could not load role relationships.",
									)}
						</span>
						<Button
							type="button"
							variant="outline"
							disabled={inclusions.isFetching}
							onClick={() => void inclusions.refetch()}
						>
							Retry
						</Button>
					</div>
				</AlertDescription>
			</Alert>
		);
	}

	if (inclusions.data) return null;

	return (
		<div role="status" aria-label="Loading role relationships">
			<Skeleton className="h-16 w-full" />
		</div>
	);
}

function AddRoleDialog({
	roleId,
	roleName,
	directIds,
}: {
	roleId: string;
	roleName: string;
	directIds: ReadonlySet<string>;
}) {
	const [addOpen, setAddOpen] = useState(false);
	const [selectedRoleId, setSelectedRoleId] = useState("");
	const [mutationError, setMutationError] = useState<string | null>(null);
	const roles = useRoles({ enabled: addOpen });
	const include = useIncludeRole();
	const availableRoles = (roles.data ?? []).filter(
		(role) =>
			role.id !== roleId && !role.is_builtin && !directIds.has(role.id),
	);
	const selectedRole = availableRoles.find(
		(role) => role.id === selectedRoleId,
	);

	const handleAddOpenChange = (open: boolean) => {
		if (include.isPending) return;
		setAddOpen(open);
		setSelectedRoleId("");
		setMutationError(null);
	};

	const handleInclude = async () => {
		if (!selectedRole || include.isPending) return;
		setMutationError(null);
		try {
			await include.mutateAsync({
				params: {
					path: {
						role_id: roleId,
						included_role_id: selectedRole.id,
					},
				},
			});
			setAddOpen(false);
			setSelectedRoleId("");
			toast.success("Role added", {
				description: `${selectedRole.name} now grants access to ${roleName}.`,
			});
		} catch (error) {
			setMutationError(
				getErrorMessage(error, "The role could not be added."),
			);
		}
	};

	return (
		<Dialog open={addOpen} onOpenChange={handleAddOpenChange}>
			<DialogTrigger asChild>
				<Button size="sm" variant="outline" className="max-sm:h-11">
					<Plus aria-hidden="true" />
					Add Role
				</Button>
			</DialogTrigger>
			<DialogContent showCloseButton={!include.isPending}>
				<DialogHeader>
					<DialogTitle>Add Role</DialogTitle>
					<DialogDescription>
						Choose a role whose access {roleName} should inherit.
					</DialogDescription>
				</DialogHeader>
				{roles.isError ? (
					<div className="space-y-2">
						<p role="alert" className="text-sm text-destructive">
							Could not load roles.
						</p>
						<Button
							size="sm"
							variant="outline"
							disabled={roles.isFetching}
							onClick={() => void roles.refetch()}
						>
							Retry
						</Button>
					</div>
				) : (
					<Command label="Search roles">
						<CommandInput placeholder="Search roles" />
						<CommandList>
							<CommandEmpty>
								{roles.isLoading
									? "Loading roles…"
									: "No roles found."}
							</CommandEmpty>
							{availableRoles.map((role) => (
								<CommandItem
									key={role.id}
									value={role.id}
									keywords={[
										role.name,
										role.description ?? "",
									]}
									disabled={include.isPending}
									onSelect={setSelectedRoleId}
									data-checked={role.id === selectedRoleId}
								>
									<span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
										{role.name}
									</span>
									{role.id === selectedRoleId && (
										<>
											<span className="sr-only">
												Selected
											</span>
										</>
									)}
								</CommandItem>
							))}
						</CommandList>
					</Command>
				)}
				{mutationError && (
					<p role="alert" className="text-sm text-destructive">
						{mutationError}
					</p>
				)}
				<DialogFooter>
					<DialogClose asChild>
						<Button
							size="sm"
							variant="outline"
							disabled={include.isPending}
						>
							Cancel
						</Button>
					</DialogClose>
					<Button
						size="sm"
						disabled={
							roles.isError || !selectedRole || include.isPending
						}
						onClick={() => void handleInclude()}
					>
						{include.isPending ? "Adding…" : "Add Role"}
					</Button>
				</DialogFooter>
			</DialogContent>
		</Dialog>
	);
}

/** Role memberships and the roles that grant access to this role. */
export function RoleRelationships({
	roleId,
	roleName,
	canManage,
}: {
	roleId: string;
	roleName: string;
	canManage: boolean;
}) {
	const inclusions = useRoleInclusions(roleId);
	const exclude = useExcludeRole();
	const dialogReturnFocus = useDialogReturnFocus();
	const [removeTarget, setRemoveTarget] = useState<RoleSummary | null>(null);
	const [removeError, setRemoveError] = useState<string | null>(null);
	const { hash } = useLocation();
	const memberOfRef = useRef<HTMLElement>(null);
	const data = inclusions.data;
	const ready = !!data;

	useEffect(() => {
		if (hash === "#member-of" && ready) {
			memberOfRef.current?.scrollIntoView?.({ block: "nearest" });
			memberOfRef.current?.focus({ preventScroll: true });
		}
	}, [hash, ready, roleId]);

	const directIds = new Set(data?.includes.map((role) => role.id));
	const nestedRoles =
		data?.effective_roles.filter((role) => !directIds.has(role.id)) ?? [];

	const handleRemove = async () => {
		if (!canManage || !removeTarget || exclude.isPending) return;
		setRemoveError(null);
		try {
			await exclude.mutateAsync({
				params: {
					path: {
						role_id: roleId,
						included_role_id: removeTarget.id,
					},
				},
			});
			toast.success("Direct role membership removed");
			setRemoveTarget(null);
		} catch (error) {
			setRemoveError(
				getErrorMessage(
					error,
					"The role inclusion could not be removed.",
				),
			);
		}
	};

	if (!data) return <RoleRelationshipsStatus inclusions={inclusions} />;

	return (
		<div className="space-y-3">
			<RoleRelationshipsStatus inclusions={inclusions} />
			<div className="grid items-start gap-6 xl:grid-cols-2">
				<section
					aria-labelledby="member-roles-heading"
					className="space-y-2"
				>
					<h2
						id="member-roles-heading"
						className="text-base font-semibold"
					>
						Roles
					</h2>
					<p className="text-sm text-muted-foreground">
						Roles that directly inherit access from this role.
					</p>
					{data.included_by.length > 0 ? (
						<RoleList roles={data.included_by} />
					) : (
						<p className="text-sm text-muted-foreground">
							No role members.
						</p>
					)}
				</section>

				<section
					id="member-of"
					aria-labelledby="member-of-heading"
					ref={memberOfRef}
					tabIndex={-1}
					className="min-w-0 space-y-2"
				>
					<div className="flex flex-wrap items-center justify-between gap-x-3">
						<h2
							id="member-of-heading"
							className="text-base font-semibold"
						>
							Member Of
						</h2>
						{canManage && (
							<AddRoleDialog
								roleId={roleId}
								roleName={roleName}
								directIds={directIds}
							/>
						)}
					</div>
					<p className="text-sm text-muted-foreground">
						Roles this role directly inherits access from.
					</p>
					{data.includes.length > 0 ? (
						<RoleList
							roles={data.includes}
							remove={canManage ? setRemoveTarget : undefined}
						/>
					) : (
						<p className="text-sm text-muted-foreground">
							No roles added.
						</p>
					)}
					{nestedRoles.length > 0 && (
						<details className="group">
							<summary className="flex min-h-8 cursor-pointer list-none items-center gap-1.5 text-sm font-medium [&::-webkit-details-marker]:hidden">
								<ChevronRight
									className="size-4 group-open:rotate-90"
									aria-hidden="true"
								/>
								Nested Roles ({nestedRoles.length})
							</summary>
							<RoleList roles={nestedRoles} />
						</details>
					)}
				</section>
			</div>

			<AlertDialog
				open={removeTarget !== null}
				onOpenChange={(open) => {
					if (!open && !exclude.isPending) {
						setRemoveError(null);
						setRemoveTarget(null);
					}
				}}
			>
				<AlertDialogContent
					{...dialogReturnFocus}
					onEscapeKeyDown={(event) => {
						if (exclude.isPending) event.preventDefault();
					}}
				>
					<AlertDialogHeader>
						<AlertDialogTitle>Remove Role</AlertDialogTitle>
						<AlertDialogDescription>
							Remove “{removeTarget?.name}” from “{roleName}”?
							People and resources using {roleName} will no longer
							receive its permissions unless another role grants
							them.
						</AlertDialogDescription>
					</AlertDialogHeader>
					{removeError && (
						<p role="alert" className="text-sm text-destructive">
							{removeError}
						</p>
					)}
					<AlertDialogFooter>
						<AlertDialogCancel
							className="min-h-11"
							disabled={exclude.isPending}
						>
							Cancel
						</AlertDialogCancel>
						<Button
							type="button"
							variant="destructive"
							className="min-h-11"
							disabled={exclude.isPending}
							onClick={() => void handleRemove()}
						>
							{exclude.isPending ? "Removing…" : "Remove Role"}
						</Button>
					</AlertDialogFooter>
				</AlertDialogContent>
			</AlertDialog>
		</div>
	);
}
