import { useEffect, useRef, useState } from "react";
import { ChevronRight, Plus, ShieldCheck, Trash2, User, X } from "lucide-react";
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
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
	Command,
	CommandEmpty,
	CommandInput,
	CommandItem,
	CommandList,
} from "@/components/ui/command";
import {
	DataTable,
	DataTableBody,
	DataTableCell,
	DataTableFooter,
	DataTableHead,
	DataTableHeader,
	DataTableRow,
} from "@/components/ui/data-table";
import {
	Dialog,
	DialogClose,
	DialogContent,
	DialogDescription,
	DialogFooter,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { SearchBox } from "@/components/search/SearchBox";
import { PaginationFooter } from "@/components/pagination/PaginationFooter";
import { OrgBadge, type OrgInfo } from "@/components/roles/ConsumerTab";
import {
	useAssignUsersToRole,
	useBulkUnassignUsers,
	useExcludeRole,
	useIncludeRole,
	useRoleInclusions,
	useRoleUserIds,
	useRoleUsersPage,
	useRoles,
} from "@/hooks/useRoles";
import { useOrgLookup } from "@/hooks/useOrganizations";
import { useUsersFiltered } from "@/hooks/useUsers";
import { getErrorMessage } from "@/lib/api-error";
import type { components } from "@/lib/v1";

type RoleSummary = components["schemas"]["RoleSummary"];
type Direction = "members" | "memberOf";

interface MemberRow {
	kind: "role" | "user";
	id: string;
	name: string;
	detail?: string | null;
	org: OrgInfo | null;
}

const NESTED_USER_LIMIT = 25;
const PAGE_SIZE = 25;

function roleRow(role: RoleSummary): MemberRow {
	return {
		kind: "role",
		id: role.id,
		name: role.name,
		detail: role.description,
		org: null,
	};
}

function userRow(user: {
	id: string;
	name?: string | null;
	email: string;
	organization_id?: string | null;
	organization_name?: string | null;
	organization_is_provider?: boolean;
}): MemberRow {
	return {
		kind: "user",
		id: user.id,
		name: user.name || user.email,
		detail: user.email,
		org: {
			id: user.organization_id ?? null,
			name: user.organization_name ?? "Platform",
			isProvider: user.organization_is_provider,
		},
	};
}

/** Static indent classes so Tailwind can see them; deeper levels share the last. */
const INDENTS = [
	"pl-0",
	"pl-3 sm:pl-6",
	"pl-6 sm:pl-12",
	"pl-9 sm:pl-18",
	"pl-12 sm:pl-24",
	"pl-15 sm:pl-30",
];
const indent = (depth: number) => INDENTS[Math.min(depth, INDENTS.length - 1)];

const rowKey = (row: MemberRow) => `${row.kind}:${row.id}`;

function matches(row: MemberRow, query: string) {
	const q = query.trim().toLowerCase();
	return (
		!q ||
		row.name.toLowerCase().includes(q) ||
		(row.detail ?? "").toLowerCase().includes(q)
	);
}

function KindIcon({ kind }: { kind: MemberRow["kind"] }) {
	const Icon = kind === "role" ? ShieldCheck : User;
	return (
		<span
			className={
				kind === "role"
					? "grid size-6 shrink-0 place-items-center rounded-md bg-primary/15 text-primary"
					: "grid size-6 shrink-0 place-items-center rounded-md bg-muted text-muted-foreground"
			}
		>
			<Icon className="size-3.5" aria-hidden="true" />
			<span className="sr-only">{kind === "role" ? "Role" : "User"}</span>
		</span>
	);
}

function MemberTreeRow({
	row,
	direction,
	depth = 0,
	via,
	onRemove,
	selection,
}: {
	row: MemberRow;
	direction: Direction;
	depth?: number;
	via?: string;
	onRemove?: (row: MemberRow) => void;
	selection?: { checked: boolean; onToggle: () => void };
}) {
	const [expanded, setExpanded] = useState(false);
	const href =
		row.kind === "role" ? `/roles/${row.id}/users` : `/users/${row.id}`;
	return (
		<>
			<DataTableRow nested={depth > 0}>
				<DataTableCell className="w-0 whitespace-nowrap">
					{selection && (
						<Checkbox
							checked={selection.checked}
							onCheckedChange={selection.onToggle}
							aria-label={`Select ${row.name}`}
						/>
					)}
				</DataTableCell>
				<DataTableCell className="w-0 whitespace-nowrap max-sm:hidden">
					{depth === 0 && (
						<span className="text-sm">
							{row.kind === "role" ? (
								<span className="text-muted-foreground">—</span>
							) : (
								<OrgBadge org={row.org} />
							)}
						</span>
					)}
				</DataTableCell>
				<DataTableCell>
					<div
						className={`flex min-w-0 items-center gap-2 ${indent(depth)}`}
					>
						{row.kind === "role" ? (
							<Button
								type="button"
								variant="ghost"
								size="icon-sm"
								className="size-6 shrink-0 max-sm:size-11"
								aria-expanded={expanded}
								aria-label={`${expanded ? "Collapse" : "Expand"} ${row.name}`}
								onClick={() => setExpanded((open) => !open)}
							>
								<ChevronRight
									className={
										expanded ? "rotate-90" : undefined
									}
									aria-hidden="true"
								/>
							</Button>
						) : (
							<span className="w-6 shrink-0 max-sm:w-11" />
						)}
						<KindIcon kind={row.kind} />
						<span className="min-w-0">
							<Link
								to={href}
								className="block font-medium break-words hover:underline"
							>
								{row.name}
							</Link>
							<span className="block text-xs [overflow-wrap:anywhere] text-muted-foreground sm:hidden">
								{[
									row.kind === "user" && depth === 0
										? row.org?.name
										: null,
									via ? `Via ${via}` : null,
									row.detail,
								]
									.filter(Boolean)
									.join(" · ")}
							</span>
						</span>
						{via && (
							<span className="hidden shrink-0 rounded-full border px-2 py-0.5 text-xs text-muted-foreground sm:inline">
								Via {via}
							</span>
						)}
					</div>
				</DataTableCell>
				<DataTableCell className="max-w-xs max-sm:hidden">
					<span className="block truncate text-muted-foreground">
						{row.detail || "-"}
					</span>
				</DataTableCell>
				<DataTableCell className="w-0 text-right">
					{onRemove && (
						<Button
							type="button"
							variant="ghost"
							size="icon-sm"
							className="max-sm:size-11"
							aria-label={`Remove ${row.name}`}
							onClick={() => onRemove(row)}
						>
							<Trash2 aria-hidden="true" />
						</Button>
					)}
				</DataTableCell>
			</DataTableRow>
			{expanded && (
				<NestedRows
					roleId={row.id}
					roleName={row.name}
					direction={direction}
					depth={depth + 1}
				/>
			)}
		</>
	);
}

function NestedRows({
	roleId,
	roleName,
	direction,
	depth,
}: {
	roleId: string;
	roleName: string;
	direction: Direction;
	depth: number;
}) {
	const inclusions = useRoleInclusions(roleId);
	const users = useRoleUsersPage(
		direction === "members" ? roleId : undefined,
		{
			limit: NESTED_USER_LIMIT,
			offset: 0,
		},
	);
	const loading =
		inclusions.isLoading || (direction === "members" && users.isLoading);
	if (loading) {
		return (
			<DataTableRow>
				<DataTableCell colSpan={5}>
					<Skeleton className="h-6 w-full" />
				</DataTableCell>
			</DataTableRow>
		);
	}
	if (inclusions.isError || users.isError) {
		return (
			<DataTableRow>
				<DataTableCell colSpan={5}>
					<span className="text-sm text-destructive">
						Could not load the members of {roleName}.
					</span>
				</DataTableCell>
			</DataTableRow>
		);
	}
	const roles =
		(direction === "members"
			? inclusions.data?.included_by
			: inclusions.data?.includes) ?? [];
	const userRows =
		direction === "members" ? (users.data?.users ?? []).map(userRow) : [];
	const hiddenUsers =
		direction === "members"
			? (users.data?.total ?? 0) - userRows.length
			: 0;
	const rows = [...roles.map(roleRow), ...userRows];
	if (rows.length === 0) {
		return (
			<DataTableRow nested>
				<DataTableCell />
				<DataTableCell className="max-sm:hidden" />
				<DataTableCell colSpan={3}>
					<span
						className={`block text-sm text-muted-foreground ${indent(depth + 1)}`}
					>
						{direction === "members"
							? "No members."
							: "Inherits from no other roles."}
					</span>
				</DataTableCell>
			</DataTableRow>
		);
	}
	return (
		<>
			{rows.map((row) => (
				<MemberTreeRow
					key={`${row.kind}:${row.id}`}
					row={row}
					direction={direction}
					depth={depth}
					via={roleName}
				/>
			))}
			{hiddenUsers > 0 && (
				<DataTableRow nested>
					<DataTableCell />
					<DataTableCell className="max-sm:hidden" />
					<DataTableCell colSpan={3}>
						<Link
							to={`/roles/${roleId}/users`}
							className={`block text-sm text-muted-foreground hover:underline ${indent(depth + 1)}`}
						>
							{hiddenUsers} more users in {roleName}
						</Link>
					</DataTableCell>
				</DataTableRow>
			)}
		</>
	);
}

function MembershipTable({
	rows,
	direction,
	emptyText,
	onRemove,
	canRemove = () => true,
	selected,
	onSelectedChange,
	footer,
}: {
	rows: MemberRow[];
	direction: Direction;
	emptyText: string;
	onRemove?: (row: MemberRow) => void;
	canRemove?: (row: MemberRow) => boolean;
	selected: ReadonlySet<string>;
	onSelectedChange: (next: Set<string>) => void;
	footer?: React.ReactNode;
}) {
	const selectable = onRemove ? rows.filter(canRemove) : [];
	const allSelected =
		selectable.length > 0 &&
		selectable.every((row) => selected.has(rowKey(row)));
	const someSelected =
		!allSelected && selectable.some((row) => selected.has(rowKey(row)));
	const toggle = (row: MemberRow) => {
		const next = new Set(selected);
		if (next.has(rowKey(row))) next.delete(rowKey(row));
		else next.add(rowKey(row));
		onSelectedChange(next);
	};
	return (
		<DataTable>
			<DataTableHeader>
				<DataTableRow>
					<DataTableHead className="w-0 whitespace-nowrap">
						{selectable.length > 0 && (
							<Checkbox
								checked={
									allSelected
										? true
										: someSelected
											? "indeterminate"
											: false
								}
								onCheckedChange={() =>
									onSelectedChange(
										allSelected
											? new Set()
											: new Set(selectable.map(rowKey)),
									)
								}
								aria-label="Select all"
							/>
						)}
					</DataTableHead>
					<DataTableHead className="w-0 whitespace-nowrap max-sm:hidden">
						Organization
					</DataTableHead>
					<DataTableHead>Name</DataTableHead>
					<DataTableHead className="max-sm:hidden">
						Details
					</DataTableHead>
					<DataTableHead className="w-0">
						<span className="sr-only">Actions</span>
					</DataTableHead>
				</DataTableRow>
			</DataTableHeader>
			<DataTableBody>
				{rows.length === 0 ? (
					<DataTableRow>
						<DataTableCell colSpan={5}>
							<span className="block py-3 text-center text-sm text-muted-foreground">
								{emptyText}
							</span>
						</DataTableCell>
					</DataTableRow>
				) : (
					rows.map((row) => {
						const removable = !!onRemove && canRemove(row);
						return (
							<MemberTreeRow
								key={rowKey(row)}
								row={row}
								direction={direction}
								onRemove={removable ? onRemove : undefined}
								selection={
									removable
										? {
												checked: selected.has(
													rowKey(row),
												),
												onToggle: () => toggle(row),
											}
										: undefined
								}
							/>
						);
					})
				)}
			</DataTableBody>
			{footer && (
				<DataTableFooter>
					<DataTableRow>
						<DataTableCell colSpan={5} className="p-0">
							{footer}
						</DataTableCell>
					</DataTableRow>
				</DataTableFooter>
			)}
		</DataTable>
	);
}

function SelectionBar({
	count,
	onRemove,
	onClear,
}: {
	count: number;
	onRemove: () => void;
	onClear: () => void;
}) {
	if (count === 0) return null;
	return (
		<div
			role="region"
			aria-label="Selected members"
			className="sticky bottom-2 flex items-center gap-3 rounded-lg bg-popover px-4 py-2 shadow-lg ring-1 ring-foreground/5 dark:ring-foreground/10"
		>
			<span className="text-sm font-medium">{count} selected</span>
			<Button
				variant="destructive"
				size="sm"
				className="ml-auto min-h-9"
				onClick={onRemove}
			>
				Remove {count}
			</Button>
			<Button
				variant="ghost"
				size="icon-sm"
				className="max-sm:size-11"
				aria-label="Clear selection"
				onClick={onClear}
			>
				<X aria-hidden="true" />
			</Button>
		</div>
	);
}

function AddMembersDialog({
	open,
	onOpenChange,
	roleId,
	roleName,
	direction,
	canManageRoles,
	excludedRoleIds,
}: {
	open: boolean;
	onOpenChange: (open: boolean) => void;
	roleId: string;
	roleName: string;
	direction: Direction;
	canManageRoles: boolean;
	excludedRoleIds: ReadonlySet<string>;
}) {
	const usersAllowed = direction === "members";
	const [kind, setKind] = useState<MemberRow["kind"]>(
		usersAllowed ? "user" : "role",
	);
	const [picked, setPicked] = useState<Set<string>>(new Set());
	const [pending, setPending] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const roles = useRoles({ enabled: open && kind === "role" });
	const users = useUsersFiltered(undefined, false, open && kind === "user");
	const assigned = useRoleUserIds(roleId, open && kind === "user");
	const orgFor = useOrgLookup();
	const assignUsers = useAssignUsersToRole({ toast: false });
	const include = useIncludeRole();

	const candidates: MemberRow[] =
		kind === "role"
			? (roles.data ?? [])
					.filter(
						(role) =>
							role.id !== roleId &&
							!role.is_builtin &&
							!excludedRoleIds.has(role.id),
					)
					.map((role) => roleRow(role))
			: (users.data ?? [])
					.filter((user) => !assigned.data?.has(user.id))
					.map((user) => ({
						kind: "user" as const,
						id: user.id,
						name: user.name || user.email,
						detail: user.email,
						org: orgFor(user.organization_id),
					}));
	const loading =
		kind === "role"
			? roles.isLoading
			: users.isLoading || assigned.isLoading;
	const loadError =
		kind === "role" ? roles.isError : users.isError || assigned.isError;

	const reset = (next: boolean) => {
		if (pending) return;
		onOpenChange(next);
		setPicked(new Set());
		setError(null);
	};

	const toggle = (id: string) =>
		setPicked((prev) => {
			const next = new Set(prev);
			if (next.has(id)) next.delete(id);
			else next.add(id);
			return next;
		});

	const submit = async () => {
		const ids = Array.from(picked);
		if (ids.length === 0 || pending) return;
		setPending(true);
		setError(null);
		try {
			if (kind === "user") {
				await assignUsers.mutateAsync({
					params: { path: { role_id: roleId } },
					body: { user_ids: ids },
				});
			} else {
				for (const id of ids) {
					await include.mutateAsync({
						params: {
							path:
								direction === "members"
									? { role_id: id, included_role_id: roleId }
									: { role_id: roleId, included_role_id: id },
						},
					});
				}
			}
			toast.success(
				`Added ${ids.length} ${kind === "user" ? "user" : "role"}${ids.length === 1 ? "" : "s"}`,
			);
			setPending(false);
			reset(false);
		} catch (err) {
			setPending(false);
			setError(getErrorMessage(err, "Could not add the selection."));
		}
	};

	return (
		<Dialog open={open} onOpenChange={reset}>
			<DialogContent showCloseButton={!pending}>
				<DialogHeader>
					<DialogTitle>
						{direction === "members"
							? "Add Members"
							: "Add Member Of"}
					</DialogTitle>
					<DialogDescription>
						{direction === "members"
							? `Choose users or roles that should get ${roleName}'s access.`
							: `Choose roles whose access ${roleName} should inherit.`}
					</DialogDescription>
				</DialogHeader>
				{usersAllowed && canManageRoles && (
					<ToggleGroup
						type="single"
						variant="outline"
						value={kind}
						onValueChange={(value) => {
							if (!value) return;
							setKind(value as MemberRow["kind"]);
							setPicked(new Set());
						}}
						aria-label="Member type"
						className="w-full"
					>
						<ToggleGroupItem value="user" className="flex-1">
							<User aria-hidden="true" />
							Users
						</ToggleGroupItem>
						<ToggleGroupItem value="role" className="flex-1">
							<ShieldCheck aria-hidden="true" />
							Roles
						</ToggleGroupItem>
					</ToggleGroup>
				)}
				{loadError ? (
					<p role="alert" className="text-sm text-destructive">
						Could not load {kind === "user" ? "users" : "roles"}.
					</p>
				) : (
					<Command
						label={`Search ${kind === "user" ? "users" : "roles"}`}
					>
						<CommandInput
							placeholder={`Search ${kind === "user" ? "users" : "roles"}`}
						/>
						<CommandList className="max-h-72">
							<CommandEmpty>
								{loading ? "Loading…" : "Nothing found."}
							</CommandEmpty>
							{candidates.map((row) => (
								<CommandItem
									key={row.id}
									value={row.id}
									keywords={[row.name, row.detail ?? ""]}
									disabled={pending}
									onSelect={toggle}
									data-checked={picked.has(row.id)}
								>
									<KindIcon kind={row.kind} />
									<span className="min-w-0 flex-1">
										<span className="block [overflow-wrap:anywhere]">
											{row.name}
										</span>
										{row.detail && (
											<span className="block truncate text-xs text-muted-foreground">
												{row.detail}
											</span>
										)}
									</span>
									{picked.has(row.id) && (
										<span className="sr-only">
											Selected
										</span>
									)}
								</CommandItem>
							))}
						</CommandList>
					</Command>
				)}
				{error && (
					<p role="alert" className="text-sm text-destructive">
						{error}
					</p>
				)}
				<DialogFooter>
					<DialogClose asChild>
						<Button variant="outline" disabled={pending}>
							Cancel
						</Button>
					</DialogClose>
					<Button
						disabled={picked.size === 0 || pending}
						onClick={() => void submit()}
					>
						{pending
							? "Adding…"
							: picked.size > 0
								? `Add ${picked.size}`
								: "Add"}
					</Button>
				</DialogFooter>
			</DialogContent>
		</Dialog>
	);
}

function SectionToolbar({
	search,
	onSearch,
	placeholder,
	onAdd,
}: {
	search: string;
	onSearch: (value: string) => void;
	placeholder: string;
	onAdd?: () => void;
}) {
	return (
		<div className="flex items-center gap-2 [&_input]:min-h-10">
			<SearchBox
				value={search}
				onChange={onSearch}
				placeholder={placeholder}
				className="flex-1"
			/>
			{onAdd && (
				<Button className="min-h-10" onClick={onAdd}>
					<Plus aria-hidden="true" />
					Add
				</Button>
			)}
		</div>
	);
}

interface RemoveTarget {
	rows: MemberRow[];
	direction: Direction;
}

function RemoveMembersDialog({
	target,
	roleId,
	roleName,
	onClose,
	onRemoved,
	onRemaining,
}: {
	target: RemoveTarget | null;
	roleId: string;
	roleName: string;
	onClose: () => void;
	onRemoved: (removed: MemberRow[]) => void;
	/** The rows still to remove after a partial failure. */
	onRemaining: (rows: MemberRow[]) => void;
}) {
	const unassign = useBulkUnassignUsers();
	const exclude = useExcludeRole();
	const [error, setError] = useState<string | null>(null);
	const [pending, setPending] = useState(false);
	const rows = target?.rows ?? [];
	const label = rows.length === 1 ? rows[0].name : `${rows.length} members`;

	const remove = async () => {
		if (!target || pending) return;
		setPending(true);
		setError(null);
		const done: MemberRow[] = [];
		try {
			const users = target.rows.filter((row) => row.kind === "user");
			if (users.length > 0) {
				await unassign.mutateAsync({
					params: { path: { role_id: roleId } },
					body: { user_ids: users.map((row) => row.id) },
				});
				done.push(...users);
			}
			for (const row of target.rows.filter((r) => r.kind === "role")) {
				await exclude.mutateAsync({
					params: {
						path:
							target.direction === "members"
								? { role_id: row.id, included_role_id: roleId }
								: { role_id: roleId, included_role_id: row.id },
					},
				});
				done.push(row);
			}
			toast.success(`Removed ${label}`);
			onRemoved(done);
			onClose();
		} catch (err) {
			// Keep the dialog open for what's left; forget what already went.
			if (done.length > 0) {
				onRemoved(done);
				onRemaining(target.rows.filter((row) => !done.includes(row)));
			}
			setError(getErrorMessage(err, `Could not remove ${label}.`));
		} finally {
			setPending(false);
		}
	};

	return (
		<AlertDialog
			open={!!target}
			onOpenChange={(open) => {
				if (!open && !pending) {
					setError(null);
					onClose();
				}
			}}
		>
			<AlertDialogContent>
				<AlertDialogHeader>
					<AlertDialogTitle>Remove {label}</AlertDialogTitle>
					<AlertDialogDescription>
						{target?.direction === "memberOf"
							? `${roleName} will stop inheriting access from ${label}.`
							: `${label} will lose the access ${roleName} grants, unless another role still grants it.`}
					</AlertDialogDescription>
				</AlertDialogHeader>
				{error && (
					<p role="alert" className="text-sm text-destructive">
						{error}
					</p>
				)}
				<AlertDialogFooter>
					<AlertDialogCancel disabled={pending}>
						Cancel
					</AlertDialogCancel>
					<Button
						variant="destructive"
						disabled={pending}
						onClick={() => void remove()}
					>
						{pending ? "Removing…" : "Remove"}
					</Button>
				</AlertDialogFooter>
			</AlertDialogContent>
		</AlertDialog>
	);
}

/** Who gets this role's access (users and roles) and which roles it inherits from. */
export function RoleMembership({
	roleId,
	roleName,
	canManage,
}: {
	roleId: string;
	roleName: string;
	canManage: boolean;
}) {
	const { hash } = useLocation();
	const memberOfRef = useRef<HTMLElement>(null);
	const inclusions = useRoleInclusions(roleId);
	const [search, setSearch] = useState("");
	const [offset, setOffset] = useState(0);
	const [parentSearch, setParentSearch] = useState("");
	const [addOpen, setAddOpen] = useState<Direction | null>(null);
	const users = useRoleUsersPage(roleId, {
		search,
		limit: PAGE_SIZE,
		offset,
	});
	const [removeTarget, setRemoveTarget] = useState<RemoveTarget | null>(null);
	const [selectedMembers, setSelectedMembers] = useState<Set<string>>(
		new Set(),
	);
	const [selectedParents, setSelectedParents] = useState<Set<string>>(
		new Set(),
	);
	const ready = !!inclusions.data;

	const userTotalLoaded = users.data?.total;
	useEffect(() => {
		// Removing the last rows of a later page leaves it empty; step back.
		if (
			userTotalLoaded !== undefined &&
			offset > 0 &&
			offset >= userTotalLoaded
		)
			setOffset(
				Math.max(0, Math.ceil(userTotalLoaded / PAGE_SIZE) - 1) *
					PAGE_SIZE,
			);
	}, [userTotalLoaded, offset]);

	useEffect(() => {
		if (hash === "#member-of" && ready) {
			memberOfRef.current?.scrollIntoView?.({ block: "nearest" });
			memberOfRef.current?.focus({ preventScroll: true });
		}
	}, [hash, ready, roleId]);

	const roleMembers =
		offset === 0
			? (inclusions.data?.included_by ?? [])
					.map(roleRow)
					.filter((row) => matches(row, search))
			: [];
	const memberRows = [
		...roleMembers,
		...(users.data?.users ?? []).map(userRow),
	];
	const parentRows = (inclusions.data?.includes ?? [])
		.map(roleRow)
		.filter((row) => matches(row, parentSearch));
	const loading = inclusions.isLoading || users.isLoading;
	const roleMemberCount = (inclusions.data?.included_by ?? []).filter(
		(role) => matches(roleRow(role), search),
	).length;
	const userTotal = users.data?.total ?? 0;
	const memberTotal = roleMemberCount + userTotal;
	const page = Math.floor(offset / PAGE_SIZE);
	const pages = Math.max(1, Math.ceil(userTotal / PAGE_SIZE));
	const chosen = (rows: MemberRow[], keys: ReadonlySet<string>) =>
		rows.filter((row) => keys.has(rowKey(row)));
	const pickedMembers = chosen(memberRows, selectedMembers);
	const pickedParents = chosen(parentRows, selectedParents);
	const changePage = (next: number) => {
		setOffset(next);
		setSelectedMembers(new Set());
	};

	return (
		<div className="flex flex-col gap-8">
			<section
				aria-labelledby="members-heading"
				className="flex flex-col gap-3"
			>
				<div>
					<h2
						id="members-heading"
						className="text-base font-semibold"
					>
						Members
					</h2>
					<p className="text-sm text-muted-foreground">
						Users and roles that get this role's access.
					</p>
				</div>
				<SectionToolbar
					search={search}
					onSearch={(value) => {
						setSearch(value);
						setOffset(0);
						setSelectedMembers(new Set());
					}}
					placeholder="Search members..."
					onAdd={() => setAddOpen("members")}
				/>
				{inclusions.isError || users.isError ? (
					<p role="alert" className="text-sm text-destructive">
						Could not load members.{" "}
						<button
							type="button"
							className="underline"
							onClick={() => {
								void inclusions.refetch();
								void users.refetch();
							}}
						>
							Retry
						</button>
					</p>
				) : loading ? (
					<div
						role="status"
						aria-label="Loading members"
						className="space-y-2"
					>
						<Skeleton className="h-10 w-full" />
						<Skeleton className="h-10 w-full" />
					</div>
				) : (
					<MembershipTable
						rows={memberRows}
						direction="members"
						emptyText={
							search
								? "No members match your search."
								: "No members yet."
						}
						onRemove={(row) =>
							setRemoveTarget({
								rows: [row],
								direction: "members",
							})
						}
						canRemove={(row) => row.kind === "user" || canManage}
						selected={selectedMembers}
						onSelectedChange={setSelectedMembers}
						footer={
							<PaginationFooter
								aria-label="Members pagination"
								className="px-4 sm:px-6"
								summary={`${memberTotal} ${memberTotal === 1 ? "member" : "members"}${pages > 1 ? ` · Page ${page + 1} of ${pages}` : ""}`}
								pending={users.isFetching}
								showControls={pages > 1}
								previousDisabled={
									page === 0 || users.isFetching
								}
								nextDisabled={
									page + 1 >= pages || users.isFetching
								}
								onPrevious={() =>
									changePage(Math.max(0, offset - PAGE_SIZE))
								}
								onNext={() => changePage(offset + PAGE_SIZE)}
							/>
						}
					/>
				)}
				<SelectionBar
					count={pickedMembers.length}
					onRemove={() =>
						setRemoveTarget({
							rows: pickedMembers,
							direction: "members",
						})
					}
					onClear={() => setSelectedMembers(new Set())}
				/>
			</section>

			<section
				id="member-of"
				ref={memberOfRef}
				tabIndex={-1}
				aria-labelledby="member-of-heading"
				className="flex flex-col gap-3 outline-none"
			>
				<div>
					<h2
						id="member-of-heading"
						className="text-base font-semibold"
					>
						Member Of
					</h2>
					<p className="text-sm text-muted-foreground">
						Roles whose access {roleName} inherits.
					</p>
				</div>
				<SectionToolbar
					search={parentSearch}
					onSearch={(value) => {
						setParentSearch(value);
						setSelectedParents(new Set());
					}}
					placeholder="Search roles..."
					onAdd={canManage ? () => setAddOpen("memberOf") : undefined}
				/>
				{inclusions.isLoading ? (
					<Skeleton className="h-10 w-full" />
				) : (
					<MembershipTable
						rows={parentRows}
						direction="memberOf"
						emptyText={
							parentSearch
								? "No roles match your search."
								: "This role doesn't inherit from any roles."
						}
						onRemove={
							canManage
								? (row) =>
										setRemoveTarget({
											rows: [row],
											direction: "memberOf",
										})
								: undefined
						}
						selected={selectedParents}
						onSelectedChange={setSelectedParents}
					/>
				)}
				<SelectionBar
					count={pickedParents.length}
					onRemove={() =>
						setRemoveTarget({
							rows: pickedParents,
							direction: "memberOf",
						})
					}
					onClear={() => setSelectedParents(new Set())}
				/>
			</section>

			<RemoveMembersDialog
				target={removeTarget}
				roleId={roleId}
				roleName={roleName}
				onClose={() => setRemoveTarget(null)}
				onRemaining={(rows) =>
					setRemoveTarget(
						(current) => current && { ...current, rows },
					)
				}
				onRemoved={(removed) => {
					const drop = (prev: Set<string>) => {
						const next = new Set(prev);
						for (const row of removed) next.delete(rowKey(row));
						return next;
					};
					if (removeTarget?.direction === "memberOf")
						setSelectedParents(drop);
					else setSelectedMembers(drop);
				}}
			/>

			{addOpen && (
				<AddMembersDialog
					open
					onOpenChange={(open) => !open && setAddOpen(null)}
					roleId={roleId}
					roleName={roleName}
					direction={addOpen}
					canManageRoles={canManage}
					excludedRoleIds={
						new Set(
							(addOpen === "members"
								? inclusions.data?.included_by
								: inclusions.data?.includes
							)?.map((role) => role.id),
						)
					}
				/>
			)}
		</div>
	);
}
