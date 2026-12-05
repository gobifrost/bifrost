/**
 * App Info Dialog Component
 *
 * Unified dialog for creating and editing applications.
 * Handles form state, validation, and API mutations.
 */

import { useEffect, useState, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useForm, useWatch } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import * as z from "zod";
import {
	Loader2,
	ChevronsUpDown,
	X,
	ChevronDown,
	ChevronRight,
	ArrowRightLeft,
	AppWindow,
} from "lucide-react";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogFooter,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import {
	Form,
	FormControl,
	FormDescription,
	FormField,
	FormItem,
	FormLabel,
	FormMessage,
} from "@/components/ui/form";
import {
	Command,
	CommandEmpty,
	CommandGroup,
	CommandInput,
	CommandItem,
	CommandList,
} from "@/components/ui/command";
import {
	Popover,
	PopoverContent,
	PopoverTrigger,
} from "@/components/ui/popover";
import {
	Collapsible,
	CollapsibleContent,
	CollapsibleTrigger,
} from "@/components/ui/collapsible";
import { LogoDropZone } from "@/components/LogoDropZone";
import { bumpEntityLogo } from "@/components/entityLogoVersions";
import { AppReplacePathDialog } from "@/components/applications/AppReplacePathDialog";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { AccessLevelSelect } from "@/components/access/AccessLevelSelect";
import { term, useTerminology } from "@/lib/terminology";
import { useRoles } from "@/hooks/useRoles";
import { useAuth } from "@/contexts/AuthContext";
import { useAuthorization } from "@/services/authorization";
import { orgTarget } from "@/lib/authorization";
import { OrganizationSelect } from "@/components/forms/OrganizationSelect";
import {
	useApplication,
	useCreateApplication,
	useDeleteApplication,
	useUpdateApplication,
} from "@/hooks/useApplications";
import {
	AlertDialog,
	AlertDialogAction,
	AlertDialogCancel,
	AlertDialogContent,
	AlertDialogDescription,
	AlertDialogFooter,
	AlertDialogHeader,
	AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Trash2 } from "lucide-react";
import { useNavigate } from "react-router-dom";
import type { components } from "@/lib/v1";

type RolePublic = components["schemas"]["RolePublic"];

const formSchema = z.object({
	name: z
		.string()
		.min(1, "Name is required")
		.max(255, "Name must be 255 characters or less"),
	slug: z
		.string()
		.min(1, "Slug is required")
		.max(255, "Slug must be 255 characters or less")
		.regex(
			/^[a-z][a-z0-9-]*$/,
			"Slug must start with a letter and contain only lowercase letters, numbers, and hyphens",
		),
	description: z.string().optional(),
	organization_id: z.string().nullable(),
	access_level: z.enum(["authenticated", "everyone", "role_based"]),
	role_ids: z.array(z.string()),
});

type FormValues = z.infer<typeof formSchema>;

interface AppInfoDialogProps {
	appSlug?: string | null;
	open: boolean;
	onOpenChange: (open: boolean) => void;
	/** Called after successful create with the new app slug */
	onCreated?: (slug: string) => void;
}

export function AppInfoDialog({
	appSlug,
	open,
	onOpenChange,
	onCreated,
}: AppInfoDialogProps) {
	const isEditing = !!appSlug;
	const savingRef = useRef(false);
	const deletingRef = useRef(false);
	const [deleting, setDeleting] = useState(false);
	const [deleteError, setDeleteError] = useState(false);
	const initializedSession = useRef<string | null>(null);
	const rolesTriggerRef = useRef<HTMLButtonElement>(null);
	const [saving, setSaving] = useState(false);
	const [saveError, setSaveError] = useState(false);
	const terminology = useTerminology();
	const { user } = useAuth();
	const authorization = useAuthorization();
	const queryClient = useQueryClient();

	const {
		data: existingApp,
		isLoading: isLoadingApp,
		isFetching: isFetchingApp,
		refetch: refetchApp,
	} = useApplication(isEditing && open ? appSlug : undefined);

	const {
		data: roles,
		isLoading: rolesLoading,
		isError: rolesError,
		isFetching: rolesFetching,
		refetch: refetchRoles,
	} = useRoles();
	const createApplication = useCreateApplication({ errorToast: false });
	const updateApplication = useUpdateApplication({ errorToast: false });
	const deleteApplication = useDeleteApplication({ errorToast: false });
	const navigate = useNavigate();

	const [rolesPopoverOpen, setRolesPopoverOpen] = useState(false);
	const [slugManuallyEdited, setSlugManuallyEdited] = useState(false);
	const [advancedOpen, setAdvancedOpen] = useState(false);
	const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false);
	const [replacePathOpen, setReplacePathOpen] = useState(false);

	const defaultOrgId = user?.organizationId ?? null;

	const form = useForm<FormValues>({
		resolver: zodResolver(formSchema),
		defaultValues: {
			name: "",
			slug: "",
			description: "",
			organization_id: defaultOrgId,
			access_level: "role_based",
			role_ids: [],
		},
	});

	const accessLevel = useWatch({
		control: form.control,
		name: "access_level",
	});
	const selectedOrganizationId = useWatch({
		control: form.control,
		name: "organization_id",
	});
	const currentOrganizationId = existingApp
		? existingApp.organization_id
		: defaultOrgId;
	const canManageCurrentScope = authorization.canAt(
		"apps.readwrite",
		orgTarget(currentOrganizationId),
	);
	const canManageSelectedScope = authorization.canAt(
		"apps.readwrite",
		orgTarget(selectedOrganizationId),
	);
	const canChooseScope = authorization.canAnywhere("apps.readwrite");
	const knownOrganizations = [
		...(defaultOrgId
			? [{ id: defaultOrgId, name: "Your organization" }]
			: []),
		...(existingApp?.organization_id
			? [
					{
						id: existingApp.organization_id,
						name: "Application organization",
					},
				]
			: []),
	];

	// Initialize each dialog session once; background refreshes must not replace the draft.
	useEffect(() => {
		if (!open) {
			initializedSession.current = null;
			return;
		}
		const sessionKey = isEditing ? `edit:${appSlug}` : "create";
		if (initializedSession.current === sessionKey) return;
		if (isEditing && !existingApp) return;
		initializedSession.current = sessionKey;
		if (existingApp && isEditing) {
			form.reset({
				name: existingApp.name,
				slug: existingApp.slug,
				description: existingApp.description ?? "",
				organization_id: existingApp.organization_id ?? null,
				access_level:
					(existingApp.access_level as
						"authenticated" | "everyone" | "role_based") ||
					"authenticated",
				role_ids: existingApp.role_ids ?? [],
			});
		} else if (!isEditing) {
			form.reset({
				name: "",
				slug: "",
				description: "",
				organization_id: defaultOrgId,
				access_level: "role_based",
				role_ids: [],
			});
		}
	}, [existingApp, isEditing, appSlug, form, open, defaultOrgId]);

	// Auto-generate slug from name (only when creating and not manually edited)
	const handleNameChange = (newName: string) => {
		form.setValue("name", newName);
		if (!slugManuallyEdited && !isEditing) {
			const generated = newName
				.toLowerCase()
				.replace(/[^a-z0-9]+/g, "-")
				.replace(/^-|-$/g, "");
			form.setValue("slug", generated);
		}
	};

	const handleSlugChange = (newSlug: string) => {
		form.setValue("slug", newSlug);
		setSlugManuallyEdited(true);
	};

	const handleClose = () => {
		if (savingRef.current || deletingRef.current) return;
		setSaveError(false);
		form.reset();
		setSlugManuallyEdited(false);
		setAdvancedOpen(false);
		onOpenChange(false);
	};

	const onSubmit = async (values: FormValues) => {
		if (
			savingRef.current ||
			deletingRef.current ||
			(isEditing && !existingApp) ||
			!canManageCurrentScope ||
			!canManageSelectedScope
		)
			return;
		savingRef.current = true;
		setSaving(true);
		setSaveError(false);
		try {
			if (isEditing && existingApp) {
				// Check if slug changed - we'll need to update the URL
				const slugChanged = values.slug !== existingApp.slug;

				await updateApplication.mutateAsync({
					params: {
						path: { application_ref: existingApp.id },
					},
					body: {
						name: values.name,
						slug: values.slug,
						description: values.description || null,
						access_level: values.access_level,
						role_ids: values.role_ids,
						scope: values.organization_id ?? "global",
					},
				});
				savingRef.current = false;
				handleClose();

				// If slug changed, trigger navigation callback with new slug
				if (slugChanged) {
					onCreated?.(values.slug);
				}
			} else {
				const result = await createApplication.mutateAsync({
					body: {
						name: values.name,
						slug: values.slug,
						description: values.description || null,
						access_level: values.access_level,
						app_model: "inline_v1",
						role_ids: values.role_ids,
						organization_id: values.organization_id || null,
					},
				});
				savingRef.current = false;
				handleClose();
				onCreated?.(result.slug);
			}
		} catch {
			setSaveError(true);
		} finally {
			savingRef.current = false;
			setSaving(false);
		}
	};

	const toggleRole = (roleId: string) => {
		const current = form.getValues("role_ids");
		if (current.includes(roleId)) {
			form.setValue(
				"role_ids",
				current.filter((id) => id !== roleId),
			);
		} else {
			form.setValue("role_ids", [...current, roleId]);
		}
	};

	const removeRole = (roleId: string) => {
		const current = form.getValues("role_ids");
		form.setValue(
			"role_ids",
			current.filter((id) => id !== roleId),
		);
	};

	const refreshLogoMetadata = () => {
		if (!existingApp) return;
		bumpEntityLogo("app", existingApp.id);
		void queryClient.invalidateQueries({
			queryKey: ["get", "/api/applications"],
		});
		void queryClient.invalidateQueries({
			queryKey: [
				"get",
				"/api/applications/{application_ref}",
				{ params: { path: { application_ref: existingApp.slug } } },
			],
		});
		void queryClient.invalidateQueries({ queryKey: ["get", "/api/home"] });
	};

	const isPending =
		saving ||
		deleting ||
		createApplication.isPending ||
		updateApplication.isPending;
	const selectedRoleIds = useWatch({
		control: form.control,
		name: "role_ids",
	});

	return (
		<Dialog open={open} onOpenChange={handleClose}>
			<DialogContent className="flex max-h-[90dvh] flex-col gap-0 overflow-hidden p-0 sm:max-w-[500px]">
				<DialogHeader className="shrink-0 border-b p-4 pr-16!">
					<div className="flex items-start gap-4">
						{isEditing && existingApp ? (
							<div inert={isPending}>
								<LogoDropZone
									uploadUrl={`/api/applications/${existingApp.id}/logo`}
									deleteUrl={`/api/applications/${existingApp.id}/logo`}
									previewUrl={`/api/applications/${existingApp.id}/logo`}
									fallback={<AppWindow className="h-6 w-6" />}
									size={40}
									onChange={refreshLogoMetadata}
								/>
							</div>
						) : null}
						<div className="min-w-0 flex-1">
							<DialogTitle>
								{isEditing
									? "Edit Application"
									: "Create Application"}
							</DialogTitle>
							<DialogDescription>
								{isEditing
									? "Update the application settings"
									: "Configure your new application"}
							</DialogDescription>
						</div>
					</div>
				</DialogHeader>

				{isEditing && isLoadingApp ? (
					<div
						role="status"
						className="flex items-center justify-center gap-3 py-8 text-sm text-muted-foreground"
					>
						<Loader2
							aria-hidden="true"
							className="h-6 w-6 animate-spin motion-reduce:animate-none"
						/>
						Loading application settings…
					</div>
				) : isEditing && !existingApp ? (
					<div
						role="alert"
						className="space-y-3 rounded-[var(--bf-radius-surface)] border border-destructive/30 p-4"
					>
						<p className="text-sm text-destructive">
							Couldn't load the application settings.
						</p>
						<Button
							type="button"
							variant="outline"
							className="min-h-11"
							disabled={isFetchingApp}
							onClick={() => void refetchApp()}
						>
							{isFetchingApp
								? "Loading…"
								: "Retry loading settings"}
						</Button>
					</div>
				) : (
					<Form {...form}>
						<form
							onSubmit={(event) => {
								void form.handleSubmit(onSubmit)(event);
							}}
							className="flex min-h-0 flex-1 flex-col overflow-hidden"
						>
							<div className="min-h-0 flex-1 overflow-y-auto p-4">
								<fieldset
									disabled={isPending}
									inert={isPending}
									className="min-w-0 space-y-4 border-0 p-0"
								>
									{canChooseScope && (
										<FormField
											control={form.control}
											name="organization_id"
											render={({ field }) => (
												<FormItem>
													<FormLabel>
														Organization
													</FormLabel>
													<FormControl>
														<OrganizationSelect
															value={field.value}
															onChange={
																field.onChange
															}
															showGlobal={true}
															loadOrganizations={authorization.canAnywhere(
																"organizations.read",
															)}
															knownOrganizations={
																knownOrganizations
															}
														/>
													</FormControl>
													<FormDescription>
														{isEditing
															? "Warning: Changing the organization will move the app to a different scope"
															: "Global apps are available to all organizations"}
													</FormDescription>
													<FormMessage />
												</FormItem>
											)}
										/>
									)}

									{/* Name */}
									<FormField
										control={form.control}
										name="name"
										render={({ field }) => (
											<FormItem>
												<FormLabel>Name</FormLabel>
												<FormControl>
													<Input
														placeholder={`My ${term(terminology, "app", "formalSingular")}`}
														{...field}
														onChange={(e) =>
															handleNameChange(
																e.target.value,
															)
														}
													/>
												</FormControl>
												<FormMessage />
											</FormItem>
										)}
									/>

									{/* Slug */}
									<FormField
										control={form.control}
										name="slug"
										render={({ field }) => (
											<FormItem>
												<FormLabel>URL Slug</FormLabel>
												<FormControl>
													<Input
														placeholder="my-application"
														{...field}
														onChange={(e) =>
															handleSlugChange(
																e.target.value,
															)
														}
													/>
												</FormControl>
												<FormDescription>
													{isEditing
														? "Warning: Changing the slug will change the app's URL"
														: `Your app will be accessible at /apps/${field.value || "..."}`}
												</FormDescription>
												<FormMessage />
											</FormItem>
										)}
									/>

									{/* Description */}
									<FormField
										control={form.control}
										name="description"
										render={({ field }) => (
											<FormItem>
												<FormLabel>
													Description
												</FormLabel>
												<FormControl>
													<Textarea
														placeholder="A brief description of your application..."
														rows={3}
														{...field}
													/>
												</FormControl>
												<FormMessage />
											</FormItem>
										)}
									/>

									{/* Access Level */}
									<FormField
										control={form.control}
										name="access_level"
										render={({ field }) => (
											<FormItem>
												<FormLabel>
													Access Level
												</FormLabel>
												<FormControl>
													<AccessLevelSelect
														value={field.value}
														onValueChange={
															field.onChange
														}
													/>
												</FormControl>
												<FormDescription>
													Controls who can view and
													use this application
												</FormDescription>
												<FormMessage />
											</FormItem>
										)}
									/>

									{/* Role Selection - Only show when role_based */}
									{accessLevel === "role_based" && (
										<FormField
											control={form.control}
											name="role_ids"
											render={({ field }) => (
												<FormItem>
													<FormLabel>
														Assigned Roles{" "}
														{field.value.length >
															0 &&
															`(${field.value.length})`}
													</FormLabel>
													{rolesError && (
														<div
															role="alert"
															className="space-y-2 text-sm"
														>
															<p className="text-destructive">
																Couldn't load
																roles. Existing
																assignments are
																retained.
															</p>
															<Button
																type="button"
																variant="outline"
																className="min-h-11"
																disabled={
																	rolesFetching
																}
																onClick={() =>
																	void refetchRoles()
																}
															>
																{rolesFetching
																	? "Loading roles…"
																	: "Retry loading roles"}
															</Button>
														</div>
													)}
													<Popover
														open={rolesPopoverOpen}
														onOpenChange={
															setRolesPopoverOpen
														}
													>
														<PopoverTrigger asChild>
															<FormControl>
																<Button
																	variant="outline"
																	role="combobox"
																	aria-expanded={
																		rolesPopoverOpen
																	}
																	ref={
																		rolesTriggerRef
																	}
																	className="min-h-11 w-full justify-between font-normal"
																	disabled={
																		rolesLoading ||
																		(rolesError &&
																			!roles)
																	}
																>
																	<span className="text-muted-foreground">
																		{rolesLoading
																			? "Loading roles..."
																			: "Select roles..."}
																	</span>
																	<ChevronsUpDown className="ml-2 h-4 w-4 shrink-0 opacity-50" />
																</Button>
															</FormControl>
														</PopoverTrigger>
														<PopoverContent
															variant="picker"
															className="p-0"
															align="start"
														>
															<Command>
																<CommandInput placeholder="Search roles..." />
																<CommandList>
																	<CommandEmpty>
																		No roles
																		found.
																	</CommandEmpty>
																	<CommandGroup>
																		{roles?.map(
																			(
																				role: RolePublic,
																			) => (
																				<CommandItem
																					key={
																						role.id
																					}
																					value={
																						role.id
																					}
																					keywords={[
																						role.name ||
																							"",
																						role.description ||
																							"",
																					]}
																					className="min-h-11"
																					data-checked={field.value.includes(
																						role.id,
																					)}
																					onSelect={() =>
																						toggleRole(
																							role.id,
																						)
																					}
																				>
																					<div className="flex min-w-0 flex-1 flex-col [overflow-wrap:anywhere]">
																						<span className="font-medium">
																							{
																								role.name
																							}
																						</span>
																						{role.description && (
																							<span className="text-xs text-muted-foreground">
																								{
																									role.description
																								}
																							</span>
																						)}
																					</div>
																				</CommandItem>
																			),
																		)}
																	</CommandGroup>
																</CommandList>
															</Command>
														</PopoverContent>
													</Popover>
													{selectedRoleIds.length >
														0 && (
														<div className="flex flex-wrap gap-2 rounded-[var(--bf-radius-surface)] border p-2">
															{selectedRoleIds.map(
																(roleId) => {
																	const role =
																		roles?.find(
																			(
																				r: RolePublic,
																			) =>
																				r.id ===
																				roleId,
																		);
																	return (
																		<Badge
																			key={
																				roleId
																			}
																			variant="secondary"
																			className="h-auto max-w-full gap-1 whitespace-normal [overflow-wrap:anywhere]"
																		>
																			{role?.name ||
																				roleId}
																			<Button
																				type="button"
																				variant="ghost"
																				size="icon-lg"
																				aria-label={`Remove ${role?.name || roleId}`}
																				onClick={() => {
																					removeRole(
																						roleId,
																					);
																					rolesTriggerRef.current?.focus();
																				}}
																			>
																				<X
																					aria-hidden="true"
																					className="h-4 w-4"
																				/>
																			</Button>
																		</Badge>
																	);
																},
															)}
														</div>
													)}
													<FormDescription>
														Users must have at least
														one of these roles to
														access the application
													</FormDescription>
													<FormMessage />
												</FormItem>
											)}
										/>
									)}

									{isEditing && existingApp && (
										<Collapsible
											open={advancedOpen}
											onOpenChange={setAdvancedOpen}
											className="border-t pt-4"
										>
											<CollapsibleTrigger asChild>
												<button
													type="button"
													className="flex min-h-11 items-center gap-2 text-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
												>
													{advancedOpen ? (
														<ChevronDown className="h-3 w-3" />
													) : (
														<ChevronRight className="h-3 w-3" />
													)}
													Advanced
												</button>
											</CollapsibleTrigger>
											<CollapsibleContent className="pt-3 space-y-2">
												<label className="text-sm font-medium">
													Source path
												</label>
												<div className="flex flex-col items-stretch gap-2 sm:flex-row sm:items-center">
													<code className="min-w-0 flex-1 bg-muted px-2 py-1.5 rounded-[var(--bf-radius-control)] text-xs font-mono [overflow-wrap:anywhere]">
														{existingApp.repo_path}
													</code>
													<Button
														type="button"
														variant="outline"
														size="sm"
														className="min-h-11"
														onClick={() =>
															setReplacePathOpen(
																true,
															)
														}
													>
														<ArrowRightLeft className="h-3 w-3 mr-1" />
														Replace…
													</Button>
												</div>
												<p className="text-xs text-muted-foreground">
													Repoint this app at a
													different source directory.
													Only do this after moving or
													renaming files.
												</p>
											</CollapsibleContent>
										</Collapsible>
									)}
								</fieldset>
							</div>
							{saveError && (
								<p
									role="alert"
									className="shrink-0 border-t px-4 py-3 text-sm text-destructive"
								>
									Couldn't save your changes. Please retry.
								</p>
							)}
							{isPending && (
								<p role="status" className="sr-only">
									Saving application settings…
								</p>
							)}
							<DialogFooter className="shrink-0 border-t p-4 sm:justify-between">
								{isEditing && existingApp ? (
									<Button
										type="button"
										variant="ghost"
										className="min-h-11 text-destructive hover:text-destructive hover:bg-destructive/10"
										onClick={() => {
											setDeleteError(false);
											setConfirmDeleteOpen(true);
										}}
										disabled={
											isPending ||
											deleteApplication.isPending
										}
									>
										<Trash2 className="mr-2 h-4 w-4" />
										Delete
									</Button>
								) : (
									<span />
								)}
								<div className="grid w-full grid-cols-2 gap-2 sm:flex sm:w-auto">
									<Button
										type="button"
										variant="outline"
										className="min-h-11"
										disabled={isPending}
										onClick={handleClose}
									>
										Cancel
									</Button>
									<Button
										type="submit"
										className="min-h-11"
										disabled={isPending}
									>
										{isPending && (
											<Loader2
												aria-hidden="true"
												className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none"
											/>
										)}
										{isPending
											? "Saving..."
											: saveError
												? "Retry save"
												: isEditing
													? "Save Changes"
													: `Create ${term(terminology, "app", "formalSingular")}`}
									</Button>
								</div>
							</DialogFooter>
						</form>
					</Form>
				)}
			</DialogContent>
			{isEditing && existingApp && (
				<AppReplacePathDialog
					app={existingApp}
					open={replacePathOpen}
					onClose={() => setReplacePathOpen(false)}
				/>
			)}
			{isEditing && existingApp && (
				<AlertDialog
					open={confirmDeleteOpen}
					onOpenChange={(next) => {
						if (!deletingRef.current) setConfirmDeleteOpen(next);
					}}
				>
					<AlertDialogContent>
						<AlertDialogHeader>
							<AlertDialogTitle>
								Delete{" "}
								{term(terminology, "app", "formalSingular")}?
							</AlertDialogTitle>
							<AlertDialogDescription>
								This will permanently delete{" "}
								<strong>{existingApp.name}</strong> and all of
								its files. This action cannot be undone.
							</AlertDialogDescription>
						</AlertDialogHeader>
						{deleteError && (
							<p
								role="alert"
								className="text-sm text-destructive"
							>
								Couldn't delete this application. Please retry.
							</p>
						)}
						{deleting && (
							<p role="status" className="sr-only">
								Deleting application…
							</p>
						)}
						<AlertDialogFooter>
							<AlertDialogCancel disabled={deleting}>
								Cancel
							</AlertDialogCancel>
							<AlertDialogAction
								className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
								disabled={deleting}
								onClick={async (event) => {
									event.preventDefault();
									if (deletingRef.current) return;
									deletingRef.current = true;
									setDeleting(true);
									setDeleteError(false);
									try {
										await deleteApplication.mutateAsync({
											params: {
												path: {
													application_ref: existingApp.id,
												},
											},
										});
										setConfirmDeleteOpen(false);
										onOpenChange(false);
										// If the user was on the code editor for this
										// app, drop them back to the apps list.
										if (
											window.location.pathname.startsWith(
												`/apps/${existingApp.slug}`,
											)
										) {
											navigate("/apps");
										}
									} catch {
										setDeleteError(true);
									} finally {
										deletingRef.current = false;
										setDeleting(false);
									}
								}}
							>
								{deleting
									? "Deleting…"
									: deleteError
										? "Retry delete"
										: "Delete"}
							</AlertDialogAction>
						</AlertDialogFooter>
					</AlertDialogContent>
				</AlertDialog>
			)}
		</Dialog>
	);
}
