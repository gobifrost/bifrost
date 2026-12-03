import { useMemo, useState } from "react";
import { AlertCircle, GitFork, Loader2, Trash2 } from "lucide-react";
import { Link } from "react-router-dom";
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
import { Combobox } from "@/components/ui/combobox";
import { EmptyState } from "@/components/ui/empty-state";
import { Label } from "@/components/ui/label";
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
	title,
	description,
	emptyMessage,
	roles,
	remove,
}: {
	title: string;
	description: string;
	emptyMessage: string;
	roles: RoleSummary[];
	remove?: (role: RoleSummary) => void;
}) {
	return (
		<section
			aria-labelledby={`${title.toLowerCase().replaceAll(" ", "-")}-heading`}
		>
			<div className="space-y-1">
				<h2
					id={`${title.toLowerCase().replaceAll(" ", "-")}-heading`}
					className="text-base font-semibold"
				>
					{title}
				</h2>
				<p className="text-sm text-muted-foreground">{description}</p>
			</div>
			{roles.length === 0 ? (
				<EmptyState
					icon={GitFork}
					title={emptyMessage}
					className="mt-3 py-6"
				/>
			) : (
				<ul className="mt-3 divide-y rounded-sm border bg-card">
					{roles.map((role) => (
						<li
							key={role.id}
							className="flex flex-col gap-3 p-4 sm:flex-row sm:items-start sm:justify-between"
						>
							<div className="min-w-0 space-y-1">
								<div className="flex flex-wrap items-center gap-2">
									<Link
										to={`/roles/${role.id}/inclusions`}
										className="font-medium [overflow-wrap:anywhere] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
									>
										{role.name}
									</Link>
									{role.is_builtin && (
										<Badge variant="outline">
											Built-in
										</Badge>
									)}
								</div>
								{role.description && (
									<p className="text-sm text-muted-foreground [overflow-wrap:anywhere]">
										{role.description}
									</p>
								)}
							</div>
							{remove && (
								<Button
									type="button"
									variant="outline"
									aria-label={`Remove ${role.name}`}
									className="min-h-11 shrink-0 text-destructive hover:text-destructive sm:min-h-9"
									onClick={() => remove(role)}
								>
									<Trash2
										className="size-4"
										aria-hidden="true"
									/>
									Remove
								</Button>
							)}
						</li>
					))}
				</ul>
			)}
		</section>
	);
}

/** Direct role relationships and the permissions inherited through them. */
export function RoleInclusionsPanel({
	roleId,
	roleName,
	canManage,
}: {
	roleId: string;
	roleName: string;
	canManage: boolean;
}) {
	const inclusions = useRoleInclusions(roleId);
	const roles = useRoles({ enabled: canManage });
	const include = useIncludeRole();
	const exclude = useExcludeRole();
	const dialogReturnFocus = useDialogReturnFocus();
	const [selectedRoleId, setSelectedRoleId] = useState("");
	const [removeTarget, setRemoveTarget] = useState<RoleSummary | null>(null);
	const [mutationError, setMutationError] = useState<string | null>(null);
	const data = inclusions.data;
	const busy = include.isPending || exclude.isPending;
	const directIds = useMemo(
		() => new Set(data?.includes.map((role) => role.id) ?? []),
		[data?.includes],
	);
	const availableRoles = useMemo(
		() =>
			(roles.data ?? []).filter(
				(role) =>
					role.id !== roleId &&
					!role.is_builtin &&
					!directIds.has(role.id),
			),
		[directIds, roleId, roles.data],
	);
	const selectedRole = availableRoles.find(
		(role) => role.id === selectedRoleId,
	);

	const handleInclude = async () => {
		if (!selectedRole || busy) return;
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
			setSelectedRoleId("");
			toast.success("Role included", {
				description: `${selectedRole.name} is now included in ${roleName}.`,
			});
		} catch (error) {
			setMutationError(
				getErrorMessage(error, "The role could not be included."),
			);
		}
	};

	const handleRemove = async () => {
		if (!removeTarget || busy) return;
		setMutationError(null);
		try {
			await exclude.mutateAsync({
				params: {
					path: {
						role_id: roleId,
						included_role_id: removeTarget.id,
					},
				},
			});
			toast.success("Role inclusion removed", {
				description: `${removeTarget.name} is no longer included in ${roleName}.`,
			});
			setRemoveTarget(null);
		} catch (error) {
			setMutationError(
				getErrorMessage(
					error,
					"The role inclusion could not be removed.",
				),
			);
		}
	};

	if (inclusions.isError && !data) {
		return (
			<div className="space-y-3">
				<Alert variant="destructive">
					<AlertCircle className="size-4" />
					<AlertDescription>
						{getErrorMessage(
							inclusions.error,
							"Role inclusions could not be loaded.",
						)}
					</AlertDescription>
				</Alert>
				<Button
					type="button"
					variant="outline"
					className="min-h-11"
					disabled={inclusions.isFetching}
					onClick={() => void inclusions.refetch()}
				>
					Retry Inclusions
				</Button>
			</div>
		);
	}

	if (!data) {
		return (
			<div
				role="status"
				aria-label="Loading role inclusions"
				className="space-y-3"
			>
				<Skeleton className="h-24 w-full" />
				<Skeleton className="h-36 w-full" />
			</div>
		);
	}

	return (
		<div className="space-y-6">
			<div className="space-y-1">
				<h2 className="text-base font-semibold">Role Inclusions</h2>
				<p className="text-sm text-muted-foreground">
					Include a role to grant its permissions to this role. Direct
					changes take effect for people and resources using{" "}
					{roleName}.
				</p>
			</div>

			{inclusions.isError && (
				<Alert>
					<AlertCircle className="size-4" />
					<AlertDescription>
						<div className="flex flex-wrap items-center gap-2">
							<span>
								Could not refresh role inclusions. Previously loaded
								relationships are still shown.
							</span>
							<Button
								type="button"
								variant="outline"
								size="sm"
								disabled={inclusions.isFetching}
								onClick={() => void inclusions.refetch()}
							>
								Retry
							</Button>
						</div>
					</AlertDescription>
				</Alert>
			)}

			{canManage ? (
				<div className="space-y-3 rounded-sm border bg-card p-4">
					<div className="space-y-1">
						<Label htmlFor="role-inclusion-picker">
							Include a Role
						</Label>
						<p className="text-sm text-muted-foreground">
							Choose a custom role to add as a direct inclusion.
						</p>
					</div>
					{roles.isError ? (
						<div className="flex flex-wrap items-center gap-3">
							<p
								role="alert"
								className="text-sm text-destructive"
							>
								Roles could not be loaded for inclusion.
							</p>
							<Button
								type="button"
								variant="outline"
								className="min-h-11"
								disabled={roles.isFetching}
								onClick={() => void roles.refetch()}
							>
								Retry Roles
							</Button>
						</div>
					) : availableRoles.length === 0 && !roles.isLoading ? (
						<p className="text-sm text-muted-foreground">
							No other custom roles are available to include.
						</p>
					) : (
						<div className="flex flex-col gap-3 sm:flex-row sm:items-end">
							<div className="min-w-0 flex-1">
								<Combobox
									id="role-inclusion-picker"
									aria-label="Role to Include"
									options={availableRoles.map((role) => ({
										value: role.id,
										label: role.name,
										description:
											role.description ?? undefined,
									}))}
									value={selectedRoleId}
									onValueChange={setSelectedRoleId}
									placeholder="Choose a role"
									searchPlaceholder="Search roles"
									emptyText="No roles found."
									isLoading={roles.isLoading}
									disabled={busy}
								/>
							</div>
							<Button
								type="button"
								className="min-h-11 sm:min-h-10"
								disabled={!selectedRole || busy}
								onClick={() => void handleInclude()}
							>
								{include.isPending && (
									<Loader2 className="size-4 animate-spin motion-reduce:animate-none" />
								)}
								Include Role
							</Button>
						</div>
					)}
				</div>
			) : (
				<p className="text-sm text-muted-foreground">
					Only Platform Admins can change role inclusions.
				</p>
			)}

			{mutationError && (
				<Alert variant="destructive">
					<AlertCircle className="size-4" />
					<AlertDescription>{mutationError}</AlertDescription>
				</Alert>
			)}

			<RoleList
				title="Includes"
				description="Roles directly included by this role."
				emptyMessage="This role has no direct inclusions."
				roles={data.includes}
				remove={
					canManage && !busy
						? (role) => {
								setMutationError(null);
								setRemoveTarget(role);
							}
						: undefined
				}
			/>
			<RoleList
				title="Included By"
				description="Roles that directly include this role."
				emptyMessage="No other roles include this role."
				roles={data.included_by}
			/>
			<RoleList
				title="Effective Roles"
				description="Roles whose permissions this role inherits directly or through another role."
				emptyMessage="This role inherits no other roles."
				roles={data.effective_roles}
			/>

			<AlertDialog
				open={removeTarget !== null}
				onOpenChange={(open) => {
					if (!open && !exclude.isPending) {
						setMutationError(null);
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
						<AlertDialogTitle>
							Remove Role Inclusion
						</AlertDialogTitle>
						<AlertDialogDescription>
							Remove “{removeTarget?.name}” from “{roleName}”?
							People and resources using {roleName} will no longer
							receive its permissions unless another role grants
							them.
						</AlertDialogDescription>
					</AlertDialogHeader>
					{mutationError && (
						<p role="alert" className="text-sm text-destructive">
							{mutationError}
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
							{exclude.isPending && (
								<Loader2 className="size-4 animate-spin motion-reduce:animate-none" />
							)}
							Remove Inclusion
						</Button>
					</AlertDialogFooter>
				</AlertDialogContent>
			</AlertDialog>
		</div>
	);
}
