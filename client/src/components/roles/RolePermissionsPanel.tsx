import { Link } from "react-router-dom";
import { useState } from "react";
import { AlertCircle, Loader2 } from "lucide-react";
import { toast } from "sonner";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SearchBox } from "@/components/search/SearchBox";
import { Skeleton } from "@/components/ui/skeleton";
import {
	Table,
	TableBody,
	TableCell,
	TableHead,
	TableHeader,
	TableRow,
} from "@/components/ui/table";
import { useRolePermissions, useUpdateRolePermissions } from "@/hooks/useRoles";
import { getErrorMessage } from "@/lib/api-error";
import { PLATFORM_ADMIN_ROLE_ID, USER_ROLE_ID } from "@/lib/builtin-roles";
import { permissionDisplayName, permissionParts } from "@/lib/permission-words";
import {
	usePermissionCatalog,
	type PermissionCatalogEntry,
} from "@/services/access";
import { useAuthorization } from "@/services/authorization";

const SCOPE_LABELS: Record<PermissionCatalogEntry["scope"], string> = {
	platform_wide: "Platform",
	per_organization: "Organization",
	varies: "Varies",
};

export function RolePermissionsPanel({
	roleId,
	isBuiltin,
}: {
	roleId: string;
	isBuiltin: boolean;
}) {
	const authorization = useAuthorization();
	const canEdit =
		!isBuiltin &&
		authorization.meets({ permission: "roles.readwrite", at: "global" });
	const query = useRolePermissions(roleId);
	const userPermissionsQuery = useRolePermissions(
		canEdit ? USER_ROLE_ID : undefined,
	);
	const catalogQuery = usePermissionCatalog();
	const update = useUpdateRolePermissions();
	const data = query.data;
	const catalog = catalogQuery.data;
	const [draft, setDraft] = useState<Set<string> | null>(null);
	const [saveError, setSaveError] = useState<string | null>(null);
	const [search, setSearch] = useState("");

	if ((query.isError && !data) || (catalogQuery.isError && !catalog)) {
		return (
			<div className="space-y-3">
				<Alert variant="destructive">
					<AlertCircle className="h-4 w-4" />
					<AlertDescription>
						{getErrorMessage(
							query.error ?? catalogQuery.error,
							"Permissions could not be loaded.",
						)}
					</AlertDescription>
				</Alert>
				<Button
					variant="outline"
					className="min-h-11"
					disabled={query.isFetching || catalogQuery.isFetching}
					onClick={() => {
						if (query.isError) void query.refetch();
						if (catalogQuery.isError) void catalogQuery.refetch();
					}}
				>
					Retry Permissions
				</Button>
			</div>
		);
	}
	if (!data || !catalog) {
		return (
			<div
				role="status"
				aria-label="Loading permissions"
				className="space-y-3"
			>
				<Skeleton className="h-11 w-full" />
				<Skeleton className="h-36 w-full" />
			</div>
		);
	}
	if (isBuiltin && roleId === PLATFORM_ADMIN_ROLE_ID) {
		return (
			<p className="text-sm text-muted-foreground">
				Platform Admin holds every permission except reading secrets,
				which always takes an explicit role.
			</p>
		);
	}

	const grantable = new Set(
		data.grantable_permissions.map((item) => item.permission),
	);
	const editable = new Set(
		data.grantable_permissions
			.filter((item) => canEdit && item.editable)
			.map((item) => item.permission),
	);
	const saved = new Set(
		data.permissions
			.map((item) => item.permission)
			.filter((permission) => grantable.has(permission)),
	);
	const selected = draft ?? saved;
	const dirty =
		draft !== null &&
		(draft.size !== saved.size ||
			[...draft].some((permission) => !saved.has(permission)));
	const addsPrivilege = data.grantable_permissions.some(
		({ permission, privileged }) =>
			privileged && selected.has(permission) && !saved.has(permission),
	);

	const inherited = new Set(
		data.inherited_permissions?.map((item) => item.permission),
	);
	const items = new Map(
		[...(data.inherited_permissions ?? []), ...data.permissions].map(
			(item) => [item.permission, item],
		),
	);
	for (const item of data.grantable_permissions) {
		if (editable.has(item.permission)) items.set(item.permission, item);
	}

	const domains = new Map(catalog.map((entry) => [entry.domain, entry]));
	const needle = search.trim().toLowerCase();
	const rows = [...items.values()]
		.map((item) => {
			const entry = domains.get(permissionParts(item.permission).domain);
			const name = permissionDisplayName(item.permission, entry);
			const matchesName = [name, item.permission, entry?.title].some(
				(value) => value?.toLowerCase().includes(needle),
			);
			return { ...item, entry, name, matchesName };
		})
		.filter(
			({ entry, matchesName }) =>
				matchesName ||
				entry?.description.toLowerCase().includes(needle),
		)
		.sort(
			(a, b) =>
				Number(b.matchesName) - Number(a.matchesName) ||
				(a.entry?.title ?? a.name).localeCompare(
					b.entry?.title ?? b.name,
				) ||
				a.name.localeCompare(b.name),
		);

	const handleSave = async () => {
		if (!dirty || update.isPending) return;
		setSaveError(null);
		try {
			await update.mutateAsync({
				params: { path: { role_id: roleId } },
				body: { grants: [...selected].sort() },
			});
			setDraft(null);
			toast.success("Permissions saved");
		} catch (error) {
			setSaveError(
				getErrorMessage(error, "Permissions could not be saved"),
			);
		}
	};

	const useUserDefaults = () => {
		const baseline = userPermissionsQuery.data?.permissions;
		if (!baseline) return;

		const defaults = new Set(baseline.map((item) => item.permission));
		const next = new Set(selected);
		for (const { permission } of data.runtime_permissions) {
			if (!editable.has(permission)) continue;
			if (defaults.has(permission)) next.add(permission);
			else next.delete(permission);
		}
		setDraft(next);
	};

	const toggleGrant = (permission: string, checked: boolean) => {
		const next = new Set(selected);
		if (checked) next.add(permission);
		else next.delete(permission);
		setDraft(next);
	};

	return (
		<div className="space-y-2">
			<div className="sticky top-0 z-10 space-y-2 bg-background py-2">
				<div className="flex flex-wrap items-center gap-2">
					<SearchBox
						value={search}
						onChange={setSearch}
						aria-label="Search permissions"
						placeholder="Search permissions..."
						className="w-full sm:max-w-xs"
					/>
					{canEdit && (
						<div className="flex flex-wrap items-center gap-2 sm:ml-auto">
							<Button
								type="button"
								variant="ghost"
								className="min-h-11"
								disabled={
									!userPermissionsQuery.data ||
									update.isPending
								}
								onClick={useUserDefaults}
							>
								Use User Defaults
							</Button>
							{dirty && (
								<Button
									variant="ghost"
									className="min-h-11"
									disabled={update.isPending}
									onClick={() => {
										setDraft(null);
										setSaveError(null);
									}}
								>
									Discard Changes
								</Button>
							)}
							<Button
								className="min-h-11"
								disabled={!dirty || update.isPending}
								onClick={() => void handleSave()}
							>
								{update.isPending && (
									<Loader2 className="mr-2 h-4 w-4 motion-safe:animate-spin" />
								)}
								Save Permissions
							</Button>
						</div>
					)}
				</div>
				{saveError && (
					<Alert variant="destructive">
						<AlertCircle className="h-4 w-4" />
						<AlertDescription>{saveError}</AlertDescription>
					</Alert>
				)}
				{addsPrivilege && (
					<p role="status" className="text-sm text-muted-foreground">
						Granting privileged permissions requires Privileged
						Access and makes holders protected accounts.
					</p>
				)}
			</div>

			<div className="rounded-sm border">
				<Table aria-label="Permissions">
					<TableHeader>
						<TableRow>
							<TableHead scope="col">Permission</TableHead>
							<TableHead
								scope="col"
								className="w-28"
								title="Platform permissions require a role assignment at the Platform boundary."
								aria-description="Platform permissions require a role assignment at the Platform boundary."
							>
								Scope
							</TableHead>
						</TableRow>
					</TableHeader>
					<TableBody>
						{rows.map(({ permission, name, entry, privileged }) => {
							const id = `grant-${permission}`;
							const canToggle = editable.has(permission);
							const isInherited = inherited.has(permission);
							return (
								<TableRow key={permission}>
									<TableCell className="whitespace-normal">
										<div className="flex min-h-7 items-center gap-x-3">
											{canToggle && (
												<Checkbox
													id={id}
													checked={selected.has(
														permission,
													)}
													disabled={update.isPending}
													onCheckedChange={(
														checked,
													) =>
														toggleGrant(
															permission,
															checked === true,
														)
													}
												/>
											)}
											{canEdit && !canToggle && (
												<span
													aria-hidden="true"
													className="size-4 shrink-0"
												/>
											)}
											<div className="flex flex-wrap items-center gap-x-2 gap-y-1">
												{canToggle ? (
													<label
														htmlFor={id}
														className="cursor-pointer font-medium"
													>
														{name}
													</label>
												) : (
													<span className="font-medium">
														{name}
													</span>
												)}
												{privileged && (
													<Badge variant="warning">
														Privileged
													</Badge>
												)}
												{isInherited && (
													<Badge
														asChild
														variant="outline"
													>
														<Link
															to={`/roles/${roleId}/users#member-of`}
															aria-label={`Inherited ${name}, view Member Of`}
														>
															Inherited
														</Link>
													</Badge>
												)}
												{canEdit &&
													!canToggle &&
													!isInherited && (
														<span className="text-xs text-muted-foreground">
															Read Only
														</span>
													)}
												{entry?.enforced === false && (
													<span className="text-xs text-muted-foreground">
														Not Enforced Yet
													</span>
												)}
											</div>
										</div>
									</TableCell>
									<TableCell>
										<span className="text-muted-foreground">
											{entry
												? SCOPE_LABELS[entry.scope]
												: "Unspecified"}
										</span>
									</TableCell>
								</TableRow>
							);
						})}
						{rows.length === 0 && (
							<TableRow>
								<TableCell
									colSpan={2}
									className="whitespace-normal"
								>
									<span className="text-muted-foreground">
										{needle
											? "No permissions match your search."
											: "This role has no permissions."}
									</span>
								</TableCell>
							</TableRow>
						)}
					</TableBody>
				</Table>
			</div>
		</div>
	);
}
