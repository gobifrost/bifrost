import { Link } from "react-router-dom";
import { useState, type ReactNode } from "react";
import { AlertCircle, Loader2, ShieldAlert } from "lucide-react";
import { toast } from "sonner";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { SearchBox } from "@/components/search/SearchBox";
import { Skeleton } from "@/components/ui/skeleton";
import { useRolePermissions, useUpdateRolePermissions } from "@/hooks/useRoles";
import { getErrorMessage } from "@/lib/api-error";
import { PLATFORM_ADMIN_ROLE_ID, USER_ROLE_ID } from "@/lib/builtin-roles";
import { permissionDisplayName, permissionParts } from "@/lib/permission-words";
import {
	usePermissionCatalog,
	type PermissionCatalogEntry,
} from "@/services/access";
import { useAuthorization } from "@/services/authorization";
const LEVELS = ["readbasic", "read", "readwrite"] as const;
type Level = (typeof LEVELS)[number];

const NO_ACCESS = "No Access";

function catalogPermissionLabel(
	permission: string,
	catalog: PermissionCatalogEntry[],
) {
	return permissionDisplayName(
		permission,
		catalog.find(
			(entry) => entry.domain === permissionParts(permission).domain,
		),
	);
}

function matchesSearch(entry: PermissionCatalogEntry, term: string) {
	const needle = term.trim().toLowerCase();
	return (
		!needle ||
		[entry.title, entry.domain, entry.description].some((text) =>
			text.toLowerCase().includes(needle),
		)
	);
}

/** Catalog areas in catalog order, the ones with identity choices first. */
function areasOf(
	entries: PermissionCatalogEntry[],
	identityDomains: Set<string>,
) {
	const areas = new Map<string, PermissionCatalogEntry[]>();
	for (const entry of entries) {
		areas.set(entry.area, [...(areas.get(entry.area) ?? []), entry]);
	}
	const hasIdentity = (list: PermissionCatalogEntry[]) =>
		list.some((entry) => identityDomains.has(entry.domain));
	return [...areas.entries()]
		.map(([area, list]) => ({ area, entries: list }))
		.sort(
			(a, b) =>
				Number(hasIdentity(b.entries)) - Number(hasIdentity(a.entries)),
		);
}

const domainId = (domain: string) => `permission-${domain}`;
const areaId = (area: string) =>
	`permission-area-${area.toLowerCase().replace(/[^a-z]+/g, "-")}`;

function PrivilegedMark() {
	return (
		<Badge variant="warning" className="gap-1">
			<ShieldAlert aria-hidden="true" className="size-3" />
			Privileged
		</Badge>
	);
}

/** Muted note for domains the evaluator does not enforce yet. */
function TakesEffectLater() {
	return (
		<span className="rounded-full border border-border px-2 py-0.5 text-xs font-normal text-muted-foreground">
			Takes Effect with R3b
		</span>
	);
}

/** Catalog prose, with `backticked` names set as code. */
function Description({ text }: { text: string }) {
	return (
		<p className="text-xs leading-5 text-muted-foreground">
			{text.split("`").map((part, index) =>
				index % 2 === 1 ? (
					<code
						key={index}
						className="rounded bg-muted/50 px-1 font-mono text-[0.92em]"
					>
						{part}
					</code>
				) : (
					part
				),
			)}
		</p>
	);
}

/** One catalog domain: what it covers, and what the role holds in it. */
function DomainRow({
	entry,
	noteLater,
	children,
}: {
	entry: PermissionCatalogEntry;
	/** Show the R3b note on this row; false when the area header carries it. */
	noteLater: boolean;
	children: ReactNode;
}) {
	return (
		<li>
			<div
				role="group"
				aria-labelledby={domainId(entry.domain)}
				className="grid gap-3 p-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-start sm:gap-6"
			>
				<div className="min-w-0 space-y-1">
					<div className="flex flex-wrap items-center gap-2">
						<h3
							id={domainId(entry.domain)}
							className="text-sm font-medium"
						>
							{entry.title}
						</h3>
						{entry.scope !== "varies" && (
							<Badge variant="secondary">
								{entry.scope === "platform_wide"
									? "Platform"
									: "Organization"}
							</Badge>
						)}
						{noteLater && <TakesEffectLater />}
					</div>
					<Description text={entry.description} />
				</div>
				{children}
			</div>
		</li>
	);
}

/** What a role holds in a domain it can't change here, by name. */
function HeldValue({
	label,
	privileged,
}: {
	label: string;
	privileged: boolean;
}) {
	return (
		<p className="flex flex-wrap items-center gap-2 text-sm sm:justify-end">
			<span
				className={label === NO_ACCESS ? "text-muted-foreground" : ""}
			>
				{label}
			</span>
			{privileged && <PrivilegedMark />}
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
	const query = useRolePermissions(roleId);
	const userPermissionsQuery = useRolePermissions(USER_ROLE_ID);
	const catalogQuery = usePermissionCatalog();
	const update = useUpdateRolePermissions();
	const data = query.data;
	const catalog = catalogQuery.data;
	const inheritedPermissions = data?.inherited_permissions ?? [];
	const [draft, setDraft] = useState<Set<string> | null>(null);
	const [saveError, setSaveError] = useState<string | null>(null);
	const [search, setSearch] = useState("");

	const canEdit =
		!isBuiltin &&
		authorization.meets({ permission: "roles.readwrite", at: "global" });
	const isPlatformAdminRole = isBuiltin && roleId === PLATFORM_ADMIN_ROLE_ID;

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
				<Skeleton className="h-20 w-full" />
				<Skeleton className="h-20 w-full" />
			</div>
		);
	}

	const vocabulary = new Set(
		data.grantable_permissions.map((p) => p.permission),
	);
	const runtimeVocabulary = new Set(
		data.runtime_permissions.map((p) => p.permission),
	);
	const editableVocabulary = new Set(
		data.grantable_permissions
			.filter((p) => canEdit && p.editable)
			.map((p) => p.permission),
	);
	const identityDomains = new Set(
		data.identity_permissions.map(
			(p) => permissionParts(p.permission).domain,
		),
	);
	const saved = new Set(
		data.permissions
			.map((p) => p.permission)
			.filter((permission) => vocabulary.has(permission)),
	);
	const selected = draft ?? saved;
	// Areas where nothing is enforced yet say so once, on the area.
	const laterAreas = new Set<string>(
		[...new Set(catalog.map((entry) => entry.area))].filter((area) =>
			catalog
				.filter((entry) => entry.area === area)
				.every((entry) => !entry.enforced),
		),
	);
	const areas = areasOf(
		catalog.filter((entry) => matchesSearch(entry, search)),
		identityDomains,
	);
	const dirty =
		draft !== null &&
		(draft.size !== saved.size ||
			[...draft].some((permission) => !saved.has(permission)));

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

		const next = new Set(selected);
		for (const permission of runtimeVocabulary) {
			if (editableVocabulary.has(permission)) next.delete(permission);
		}
		for (const { permission } of baseline) {
			if (
				runtimeVocabulary.has(permission) &&
				editableVocabulary.has(permission)
			) {
				next.add(permission);
			}
		}
		setDraft(next);
	};

	const domainControl = (entry: PermissionCatalogEntry) => {
		const { domain } = entry;
		const editable = data.grantable_permissions.filter(
			({ permission }) =>
				permissionParts(permission).domain === domain &&
				editableVocabulary.has(permission),
		);
		const held = data.permissions.filter(
			({ permission }) =>
				permissionParts(permission).domain === domain &&
				!editableVocabulary.has(permission),
		);
		const heldValue = (
			<HeldValue
				label={
					held.length > 0
						? held
								.map(({ permission }) =>
									permissionDisplayName(permission, entry),
								)
								.join(", ")
						: NO_ACCESS
				}
				privileged={held.some((item) => item.privileged)}
			/>
		);
		if (editable.length === 0) return heldValue;

		const levels = LEVELS.filter((level) =>
			editableVocabulary.has(`${domain}.${level}`),
		);
		const activeLevel = levels
			.filter((level) => selected.has(`${domain}.${level}`))
			.at(-1);
		const checkboxes = editable.filter(({ permission }) => {
			const { action, all } = permissionParts(permission);
			return all || !LEVELS.includes(action as Level);
		});

		return (
			<div className="space-y-1">
				{levels.length > 0 && (
					<RadioGroup
						value={activeLevel ?? "none"}
						onValueChange={(value) => {
							const next = new Set(selected);
							const selectedIndex = levels.indexOf(
								value as Level,
							);
							for (const [index, level] of levels.entries()) {
								const permission = `${domain}.${level}`;
								if (index <= selectedIndex)
									next.add(permission);
								else next.delete(permission);
							}
							setDraft(next);
						}}
						className="flex flex-wrap gap-x-6 gap-y-1 sm:justify-end"
						aria-label={entry.title}
					>
						<div className="flex min-h-11 items-center gap-2">
							<RadioGroupItem
								id={`${domain}-none`}
								value="none"
							/>
							<Label htmlFor={`${domain}-none`}>None</Label>
						</div>
						{levels.map((level, index) => {
							const id = `${domain}-${level}`;
							const permission = `${domain}.${level}`;
							const privileged = levels
								.slice(0, index + 1)
								.some((included) =>
									editable.some(
										(item) =>
											item.permission ===
												`${domain}.${included}` &&
											item.privileged,
									),
								);
							return (
								<div
									key={level}
									className="flex min-h-11 items-center gap-2"
								>
									<RadioGroupItem id={id} value={level} />
									<Label htmlFor={id}>
										{permissionDisplayName(
											permission,
											entry,
										)}
									</Label>
									{privileged && <PrivilegedMark />}
								</div>
							);
						})}
					</RadioGroup>
				)}
				{checkboxes.length > 0 && (
					<div className="flex flex-wrap gap-x-6 gap-y-1 sm:justify-end">
						{checkboxes.map(({ permission, privileged }) => {
							const id = `permission-choice-${permission}`;
							return (
								<div
									key={permission}
									className="flex min-h-11 items-center gap-2"
								>
									<Checkbox
										id={id}
										checked={selected.has(permission)}
										onCheckedChange={(checked) => {
											const next = new Set(selected);
											if (checked === true)
												next.add(permission);
											else next.delete(permission);
											setDraft(next);
										}}
									/>
									<Label htmlFor={id}>
										{permissionDisplayName(
											permission,
											entry,
										)}
									</Label>
									{privileged && <PrivilegedMark />}
								</div>
							);
						})}
					</div>
				)}
				{held.length > 0 && heldValue}
			</div>
		);
	};

	return (
		<div className="space-y-6">
			{!isBuiltin && !canEdit && (
				<p className="text-sm text-muted-foreground">
					You can view this role's permissions but not change them.
				</p>
			)}
			<p className="text-sm text-muted-foreground">
				Platform permissions take effect only when the role is assigned
				at the Platform boundary.
			</p>
			<p className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
				<PrivilegedMark />
				Anyone holding a privileged permission becomes a protected
				account: only a Platform Admin can change their profile,
				sign-in, or roles.
			</p>
			{inheritedPermissions.length > 0 && (
				<section
					aria-labelledby="inherited-permissions-heading"
					className="space-y-3"
				>
					<div className="space-y-1">
						<h2
							id="inherited-permissions-heading"
							className="text-base font-semibold"
						>
							Inherited Permissions
						</h2>
						<p className="text-sm text-muted-foreground">
							Granted through roles listed under{" "}
							<Link
								to={`/roles/${roleId}/users#member-of`}
								className="underline"
							>
								Member Of
							</Link>
							.
						</p>
					</div>
					<ul className="flex flex-wrap gap-2 rounded-sm border border-border/70 p-3">
						{inheritedPermissions.map((permission) => (
							<li key={permission.permission}>
								<Badge
									variant="secondary"
									className="h-auto whitespace-normal py-1"
								>
									{catalogPermissionLabel(
										permission.permission,
										catalog,
									)}
									{permission.privileged && (
										<span className="ml-1">
											· Privileged
										</span>
									)}
								</Badge>
							</li>
						))}
					</ul>
				</section>
			)}

			{runtimeVocabulary.size > 0 && (
				<section
					aria-labelledby="everyday-access-heading"
					className="space-y-3"
				>
					<div className="flex flex-wrap items-center justify-between gap-3">
						<div>
							<h2
								id="everyday-access-heading"
								className="text-base font-semibold"
							>
								Everyday Access
							</h2>
							<p className="mt-1 text-sm text-muted-foreground">
								Common capabilities for people and custom
								identities using this base role.
							</p>
						</div>
						{canEdit && (
							<Button
								type="button"
								variant="outline"
								className="min-h-11"
								disabled={
									userPermissionsQuery.isLoading ||
									!userPermissionsQuery.data
								}
								onClick={useUserDefaults}
							>
								Use User Defaults
							</Button>
						)}
					</div>
				</section>
			)}

			{isPlatformAdminRole ? (
				<p className="rounded-[var(--bf-radius-surface)] border border-border/70 p-4 text-sm">
					Platform Admin holds every permission except reading
					secrets, which always takes an explicit role.
				</p>
			) : (
				<div className="space-y-6">
					<SearchBox
						value={search}
						onChange={setSearch}
						aria-label="Search permissions"
						placeholder="Search permissions..."
						className="w-full sm:max-w-md"
					/>
					{areas.length === 0 ? (
						<p className="text-sm text-muted-foreground">
							No permissions match your search.
						</p>
					) : (
						areas.map(({ area, entries }) => (
							<section
								key={area}
								aria-labelledby={areaId(area)}
								className="space-y-2"
							>
								<div className="flex flex-wrap items-center gap-2">
									<h2
										id={areaId(area)}
										className="text-base font-semibold"
									>
										{area}
									</h2>
									{laterAreas.has(area) && (
										<TakesEffectLater />
									)}
								</div>
								<ul className="divide-y divide-border/70 rounded-[var(--bf-radius-surface)] border border-border/70">
									{entries.map((entry) => (
										<DomainRow
											key={entry.domain}
											entry={entry}
											noteLater={
												!entry.enforced &&
												!laterAreas.has(area)
											}
										>
											{domainControl(entry)}
										</DomainRow>
									))}
								</ul>
							</section>
						))
					)}
				</div>
			)}

			{canEdit && (
				<div className="space-y-3">
					{saveError && (
						<Alert variant="destructive">
							<AlertCircle className="h-4 w-4" />
							<AlertDescription>{saveError}</AlertDescription>
						</Alert>
					)}
					<div className="flex flex-col gap-2 sm:flex-row sm:justify-end">
						<Button
							variant="outline"
							className="min-h-11"
							disabled={!dirty || update.isPending}
							onClick={() => {
								setDraft(null);
								setSaveError(null);
							}}
						>
							Discard Changes
						</Button>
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
				</div>
			)}
		</div>
	);
}
