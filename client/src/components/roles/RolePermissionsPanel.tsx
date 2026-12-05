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

function PermissionDescription({ description }: { description: string }) {
	return (
		<p className="text-xs leading-5 text-muted-foreground">
			{description
				.split("`")
				.map((part, index) =>
					index % 2 === 1 ? <code key={index}>{part}</code> : part,
				)}
		</p>
	);
}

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

	const resources = new Map<string, typeof rows>();
	for (const row of rows) {
		const key = row.entry?.domain ?? row.permission;
		const grants = resources.get(key);
		if (grants) grants.push(row);
		else resources.set(key, [row]);
	}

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
				<Table aria-label="Permissions" className="table-fixed">
					<TableHeader>
						<TableRow>
							<TableHead scope="col">
								Resource and Permissions
							</TableHead>
							<TableHead
								scope="col"
								className="hidden w-28 sm:table-cell"
								title="Platform permissions require a role assignment at the Platform boundary."
								aria-description="Platform permissions require a role assignment at the Platform boundary."
							>
								Scope
							</TableHead>
						</TableRow>
					</TableHeader>
					<TableBody>
						{[...resources].map(([key, grants]) => {
							const entry = grants[0].entry;
							const title = entry?.title ?? grants[0].name;
							const titleId = `permission-resource-${key}`;
							const scope = entry
								? SCOPE_LABELS[entry.scope]
								: "Unspecified";
							return (
								<TableRow key={key}>
									<TableCell className="whitespace-normal">
										<div className="grid items-start gap-2 py-1 lg:grid-cols-2 lg:gap-4">
											<div className="min-w-0 space-y-1">
												<div className="flex flex-wrap items-baseline gap-x-2">
													<h3
														id={titleId}
														className="font-medium"
													>
														{title}
													</h3>
													<span className="text-xs text-muted-foreground sm:hidden">
														{scope}
													</span>
													{entry?.enforced ===
														false && (
														<span className="text-xs text-muted-foreground">
															Not Enforced Yet
														</span>
													)}
												</div>
												{entry && (
													<PermissionDescription
														description={
															entry.description
														}
													/>
												)}
											</div>
											<div
												role="group"
												aria-labelledby={titleId}
												className="flex flex-wrap items-start gap-x-4 gap-y-1"
											>
												{grants.map(
													({
														permission,
														name,
														privileged,
													}) => {
														const id = `grant-${permission}`;
														const canToggle =
															editable.has(
																permission,
															);
														const isInherited =
															inherited.has(
																permission,
															);
														return (
															<div
																key={permission}
																className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1"
															>
																{canToggle ? (
																	<label
																		htmlFor={
																			id
																		}
																		className="flex min-h-8 cursor-pointer items-center gap-2"
																	>
																		<Checkbox
																			id={
																				id
																			}
																			checked={selected.has(
																				permission,
																			)}
																			disabled={
																				update.isPending
																			}
																			onCheckedChange={(
																				checked,
																			) =>
																				toggleGrant(
																					permission,
																					checked ===
																						true,
																				)
																			}
																		/>
																		{name}
																	</label>
																) : (
																	<span className="flex min-h-8 items-center">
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
																			Read
																			Only
																		</span>
																	)}
															</div>
														);
													},
												)}
											</div>
										</div>
									</TableCell>
									<TableCell className="hidden sm:table-cell">
										<span className="text-muted-foreground">
											{scope}
										</span>
									</TableCell>
								</TableRow>
							);
						})}
						{resources.size === 0 && (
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
