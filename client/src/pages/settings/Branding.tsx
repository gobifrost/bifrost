import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
	CardTitle,
} from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { toast } from "sonner";
import { Loader2, Upload, Palette, RotateCcw, Type } from "lucide-react";
import {
	updateBranding,
	uploadLogo,
	resetLogo,
	resetColor,
	resetApplicationName,
	getBranding,
} from "@/hooks/useBranding";
import { createBrandPalette } from "@/lib/brand-palette";
import { applyBrandingTheme, type BrandingSettings } from "@/lib/branding";
import {
	DEFAULT_TERMINOLOGY,
	mergeTerminology,
	serializeTerminology,
	type BrandingTerminologyInput,
	type ProductTermKey,
	type Terminology,
} from "@/lib/terminology";
import { useOrgScope } from "@/contexts/OrgScopeContext";
import type { components } from "@/lib/v1";
import { SettingsReadError } from "./SettingsReadError";

const TERMINOLOGY_ROWS: Array<{
	key: ProductTermKey;
	label: string;
	description: string;
}> = [
	{
		key: "app",
		label: "Apps / Applications",
		description: "Main built experiences, e.g. Games",
	},
	{
		key: "agent",
		label: "Agents",
		description: "AI workers or personas, e.g. Characters",
	},
	{
		key: "form",
		label: "Forms",
		description: "Guided workflow launch interfaces",
	},
];

const DEFAULT_PREVIEW_PRIMARY_COLOR = createBrandPalette(null).light.primary;
const primaryColorPlaceholder = DEFAULT_PREVIEW_PRIMARY_COLOR;

type Settings = components["schemas"]["BrandingSettings"];

const QUERY_KEY = ["settings", "branding"] as const;

/** A branding change. A failed one shows its reason, at once when offline. */
function useBrandingChange<Output, Input = void>(
	change: (input: Input) => Promise<Output>,
	onSuccess: (output: Output) => void,
) {
	return useMutation({
		mutationFn: (input: Input) => change(input),
		networkMode: "always",
		onSuccess: (output) => onSuccess(output),
		onError: (error) =>
			toast.error("Error", { description: error.message }),
	});
}

function brandingPrimaryColorUpdate(
	primaryColor: string,
	hasCustomPrimaryColor: boolean,
) {
	return hasCustomPrimaryColor ? { primary_color: primaryColor } : {};
}

export function Branding() {
	const { refreshBranding } = useOrgScope();
	const queryClient = useQueryClient();
	// Read once per visit: the drafts below start from this read, and every
	// control is locked while a read runs.
	const query = useQuery({
		queryKey: QUERY_KEY,
		queryFn: getBranding,
		gcTime: 0,
		networkMode: "always",
		refetchOnWindowFocus: false,
	});
	const branding = query.data;
	const locked = query.isError || query.isFetching;

	const [draftsLoaded, setDraftsLoaded] = useState(false);
	const [primaryColor, setPrimaryColor] = useState(
		DEFAULT_PREVIEW_PRIMARY_COLOR,
	);
	const [hasCustomPrimaryColor, setHasCustomPrimaryColor] = useState(false);
	const [applicationName, setApplicationName] = useState("");
	const [terminology, setTerminology] =
		useState<Terminology>(DEFAULT_TERMINOLOGY);

	const showColor = (data: Settings | null) => {
		setPrimaryColor(data?.primary_color || DEFAULT_PREVIEW_PRIMARY_COLOR);
		setHasCustomPrimaryColor(Boolean(data?.primary_color));
	};
	const showTerminology = (data: Settings | null) =>
		setTerminology(
			mergeTerminology(data?.terminology as BrandingTerminologyInput),
		);

	if (!draftsLoaded && branding !== undefined) {
		setDraftsLoaded(true);
		showColor(branding);
		showTerminology(branding);
		setApplicationName(branding?.application_name ?? "");
	}

	const refresh = async () => {
		const { data, isError } = await query.refetch();
		if (data && !isError) {
			applyBrandingTheme(data as BrandingSettings);
			refreshBranding();
		}
	};

	const showUpdated = (updated: Settings) => {
		// Leave the cache empty if the page closed while the change was saving.
		queryClient.setQueryData<Settings | null>(QUERY_KEY, (current) =>
			current === undefined ? undefined : updated,
		);
		refreshBranding();
	};

	const saveTheme = () =>
		updateBranding({
			...brandingPrimaryColorUpdate(primaryColor, hasCustomPrimaryColor),
			terminology: serializeTerminology(terminology),
		});

	const colorUpdate = useBrandingChange(saveTheme, (updated) => {
		setHasCustomPrimaryColor(Boolean(updated.primary_color));
		applyBrandingTheme(updated as BrandingSettings);
		showUpdated(updated);
		toast.success("Branding updated", {
			description: "Primary color has been updated successfully",
		});
	});

	const colorReset = useBrandingChange(resetColor, (updated) => {
		showColor(updated);
		applyBrandingTheme(updated as BrandingSettings);
		showUpdated(updated);
		toast.success("Color reset", {
			description: "Primary color has been reset to default",
		});
	});

	const terminologyUpdate = useBrandingChange(saveTheme, (updated) => {
		showTerminology(updated);
		applyBrandingTheme(updated as BrandingSettings);
		showUpdated(updated);
		toast.success("Terminology updated", {
			description: "Product labels have been updated successfully",
		});
	});

	const nameUpdate = useBrandingChange(
		async (name: string) => ({
			name,
			// Empty input clears the custom name back to the default.
			updated: name
				? await updateBranding({ application_name: name })
				: await resetApplicationName(),
		}),
		({ name, updated }) => {
			setApplicationName(updated.application_name ?? "");
			showUpdated(updated);
			toast.success("Application name updated", {
				description: name
					? `Now showing "${name}"`
					: "Reverted to the default name",
			});
		},
	);

	const nameReset = useBrandingChange(resetApplicationName, (updated) => {
		setApplicationName(updated.application_name ?? "");
		showUpdated(updated);
		toast.success("Application name reset", {
			description: "Reverted to the default name",
		});
	});

	const colorBusy = colorUpdate.isPending || colorReset.isPending;
	const nameBusy = nameUpdate.isPending || nameReset.isPending;

	const updateTerm = (
		key: ProductTermKey,
		field: "singular" | "plural",
		value: string,
	) => {
		setTerminology((current) =>
			mergeTerminology({
				app: {
					singular: current.app.singular,
					plural: current.app.plural,
				},
				agent: {
					singular: current.agent.singular,
					plural: current.agent.plural,
				},
				form: {
					singular: current.form.singular,
					plural: current.form.plural,
				},
				[key]: {
					singular:
						field === "singular" ? value : current[key].singular,
					plural: field === "plural" ? value : current[key].plural,
				},
			}),
		);
	};

	if (query.isPending) {
		return (
			<div className="flex items-center justify-center h-64">
				<Loader2 className="h-8 w-8 animate-spin motion-reduce:animate-none" />
			</div>
		);
	}

	if (branding === undefined) {
		return (
			<SettingsReadError
				resource="branding settings"
				cached={false}
				pending={query.isFetching}
				onRetry={() => void query.refetch()}
			/>
		);
	}

	const previewPalette = createBrandPalette(
		hasCustomPrimaryColor ? primaryColor : null,
	);
	return (
		<div className="space-y-6">
			{query.isError ? (
				<SettingsReadError
					resource="branding settings"
					cached
					pending={query.isFetching}
					onRetry={() => void refresh()}
				/>
			) : null}
			{/* Application Name */}
			<Card>
				<CardHeader>
					<CardTitle className="flex items-center gap-2">
						<Type className="h-5 w-5" />
						Application Name
					</CardTitle>
					<CardDescription>
						Shown on the login screen, browser tab, and header.
						Leave blank to use the default.
					</CardDescription>
				</CardHeader>
				<CardContent className="space-y-4">
					<div className="space-y-2">
						<Label htmlFor="applicationName">Name</Label>
						<Input
							id="applicationName"
							type="text"
							value={applicationName}
							onChange={(e) => setApplicationName(e.target.value)}
							placeholder="Bifrost"
							maxLength={40}
							className="max-w-sm"
						/>
					</div>
					<div className="flex flex-wrap gap-2">
						<Button
							onClick={() =>
								nameUpdate.mutate(applicationName.trim())
							}
							disabled={nameBusy || locked}
							variant="default"
						>
							{nameUpdate.isPending ? (
								<Loader2 className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none" />
							) : null}
							Update Name
						</Button>
						<Button
							onClick={() => nameReset.mutate()}
							disabled={nameBusy || locked}
							variant="outline"
							size="icon"
							title="Reset to default name"
							aria-label="Reset to default name"
							className="size-11 sm:size-9"
						>
							{nameReset.isPending ? (
								<Loader2 className="h-4 w-4 animate-spin motion-reduce:animate-none" />
							) : (
								<RotateCcw className="h-4 w-4" />
							)}
						</Button>
					</div>
				</CardContent>
			</Card>

			{/* Primary Color */}
			<Card>
				<CardHeader>
					<CardTitle className="flex items-center gap-2">
						<Palette className="h-5 w-5" />
						Primary Color
					</CardTitle>
					<CardDescription>
						Choose your organization's primary brand color
					</CardDescription>
				</CardHeader>
				<CardContent className="space-y-4">
					<div className="flex flex-wrap items-center gap-4">
						<div className="space-y-2">
							<Label htmlFor="primaryColor">Color (Hex)</Label>
							<Input
								id="primaryColor"
								type="text"
								value={primaryColor}
								onChange={(e) => {
									setPrimaryColor(e.target.value);
									setHasCustomPrimaryColor(true);
								}}
								placeholder={primaryColorPlaceholder}
								className="w-32 font-mono"
							/>
						</div>
						<div className="space-y-2">
							<Label>Preview</Label>
							<div
								className="h-10 w-20 rounded-[var(--bf-radius-control)] ring-1 ring-border"
								style={{ backgroundColor: primaryColor }}
							/>
						</div>
					</div>
					<div
						className="grid gap-3 sm:grid-cols-2"
						aria-label="Brand appearance preview"
					>
						{(["light", "dark"] as const).map((mode) => (
							<div
								key={mode}
								className="overflow-hidden rounded-[var(--bf-radius-surface)] border"
								style={{
									backgroundColor:
										mode === "light"
											? "#f7f9fa"
											: "#08090b",
									color:
										mode === "light"
											? "#11151a"
											: "#f7f9fb",
								}}
							>
								<div className="flex flex-wrap items-center justify-between gap-2 p-3">
									<span className="text-xs">
										{mode === "light"
											? "Light theme"
											: "Dark theme"}
									</span>
									<span
										className="rounded-[var(--bf-radius-control)] px-3 py-1.5 text-xs font-medium"
										style={{
											backgroundColor:
												previewPalette[mode].primary,
											color: previewPalette[mode]
												.primaryForeground,
										}}
									>
										Primary action
									</span>
								</div>
								<div
									role="img"
									aria-label={`${mode} theme activity gradient`}
									className="h-1"
									style={{
										background:
											previewPalette[mode]
												.activityGradient,
									}}
								/>
							</div>
						))}
					</div>
					<p className="text-xs text-muted-foreground">
						Action colors and activity gradients adapt to your brand
						in each theme.
					</p>
					<div className="flex flex-wrap gap-2">
						<Button
							onClick={() => colorUpdate.mutate()}
							disabled={colorBusy || locked}
							variant="default"
						>
							{colorUpdate.isPending ? (
								<Loader2 className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none" />
							) : null}
							Update Color
						</Button>
						<Button
							onClick={() => colorReset.mutate()}
							disabled={colorBusy || locked}
							variant="outline"
							size="icon"
							title="Reset to default color"
							aria-label="Reset to default color"
							className="size-11 sm:size-9"
						>
							{colorReset.isPending ? (
								<Loader2 className="h-4 w-4 animate-spin motion-reduce:animate-none" />
							) : (
								<RotateCcw className="h-4 w-4" />
							)}
						</Button>
					</div>
				</CardContent>
			</Card>

			<Card>
				<CardHeader>
					<CardTitle>Product Terminology</CardTitle>
					<CardDescription>
						Rename fixed platform nouns before the UI renders
					</CardDescription>
				</CardHeader>
				<CardContent className="space-y-5">
					<div className="space-y-4">
						{TERMINOLOGY_ROWS.map((row) => (
							<div
								key={row.key}
								className="grid gap-3 md:grid-cols-[minmax(0,1fr)_160px_160px]"
							>
								<div className="space-y-1">
									<Label>{row.label}</Label>
									<p className="text-sm text-muted-foreground">
										{row.description}
									</p>
								</div>
								<div className="space-y-2">
									<Label htmlFor={`${row.key}-singular`}>
										Singular
									</Label>
									<Input
										id={`${row.key}-singular`}
										value={terminology[row.key].singular}
										onChange={(e) =>
											updateTerm(
												row.key,
												"singular",
												e.target.value,
											)
										}
									/>
								</div>
								<div className="space-y-2">
									<Label htmlFor={`${row.key}-plural`}>
										Plural
									</Label>
									<Input
										id={`${row.key}-plural`}
										value={terminology[row.key].plural}
										onChange={(e) =>
											updateTerm(
												row.key,
												"plural",
												e.target.value,
											)
										}
									/>
								</div>
							</div>
						))}
					</div>
					<div className="flex flex-wrap gap-2">
						<Button
							onClick={() => terminologyUpdate.mutate()}
							disabled={terminologyUpdate.isPending || locked}
						>
							{terminologyUpdate.isPending ? (
								<Loader2 className="mr-2 h-4 w-4 animate-spin motion-reduce:animate-none" />
							) : null}
							Update Terminology
						</Button>
					</div>
				</CardContent>
			</Card>

			{/* Logos */}
			<Card>
				<CardHeader>
					<CardTitle className="flex items-center gap-2">
						<Upload className="h-5 w-5" />
						Brand Logos
					</CardTitle>
					<CardDescription>
						Upload logos for your organization (PNG, JPG, or SVG,
						max 5MB)
					</CardDescription>
				</CardHeader>
				<CardContent>
					<div className="grid grid-cols-1 md:grid-cols-2 gap-6">
						<LogoPanel
							type="square"
							label="Square Logo (1:1 ratio)"
							recommended="512×512 px"
							imageClassName="max-h-24 max-w-24 object-contain"
							url={branding?.square_logo_url}
							locked={locked}
							onUploaded={refresh}
							onReset={showUpdated}
						/>
						<LogoPanel
							type="rectangle"
							label="Horizontal Logo (~4:1 ratio)"
							recommended="800×200 px"
							imageClassName="max-h-12 max-w-48 object-contain"
							url={branding?.rectangle_logo_url}
							locked={locked}
							onUploaded={refresh}
							onReset={showUpdated}
						/>
					</div>
				</CardContent>
			</Card>
		</div>
	);
}

/** One logo: drop, browse for or reset the image. */
function LogoPanel({
	type,
	label,
	recommended,
	imageClassName,
	url,
	locked,
	onUploaded,
	onReset,
}: {
	type: "square" | "rectangle";
	label: string;
	recommended: string;
	imageClassName: string;
	url: string | null | undefined;
	locked: boolean;
	onUploaded: () => Promise<void>;
	onReset: (updated: Settings) => void;
}) {
	const [dragActive, setDragActive] = useState(false);
	const name = type === "square" ? "Square" : "Rectangle";
	const inputId = `${type}LogoInput`;

	const logoUpload = useBrandingChange(
		async (file: File) => {
			await uploadLogo(type, file);
			await onUploaded();
		},
		() =>
			toast.success("Logo uploaded", {
				description: `${name} logo has been updated successfully`,
			}),
	);
	const logoReset = useBrandingChange(
		() => resetLogo(type),
		(updated) => {
			applyBrandingTheme(updated as BrandingSettings);
			onReset(updated);
			toast.success("Logo reset", {
				description: `${name} logo has been reset to default`,
			});
		},
	);
	const inactive = logoUpload.isPending || logoReset.isPending || locked;

	const upload = (file: File | undefined) => {
		if (!file || locked) return;
		if (!file.type.startsWith("image/")) {
			toast.error("Invalid file type", {
				description: "Please upload an image file (PNG, JPG, or SVG)",
			});
			return;
		}
		if (file.size > 5 * 1024 * 1024) {
			toast.error("File too large", {
				description: "Please upload an image smaller than 5MB",
			});
			return;
		}
		logoUpload.mutate(file);
	};
	const handleDrag = (event: React.DragEvent, active: boolean) => {
		event.preventDefault();
		event.stopPropagation();
		setDragActive(active);
	};
	const browse = () => document.getElementById(inputId)?.click();

	return (
		<div className="space-y-3">
			<div className="flex items-center justify-between">
				<Label>{label}</Label>
				{url && (
					<Button
						size="sm"
						variant="ghost"
						onClick={() => logoReset.mutate()}
						aria-label={`Reset ${type} logo`}
						disabled={inactive}
					>
						{logoReset.isPending ? (
							<Loader2 className="h-4 w-4 animate-spin motion-reduce:animate-none" />
						) : (
							<RotateCcw className="h-4 w-4" />
						)}
					</Button>
				)}
			</div>
			<p className="text-xs text-muted-foreground">
				Recommended: {recommended}
			</p>
			<div
				className={`relative border-2 border-dashed rounded-[var(--bf-radius-surface)] p-6 transition-colors duration-[var(--bf-motion-feedback)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring h-48 flex items-center justify-center ${
					dragActive ? "border-primary bg-primary/5" : "border-border"
				} ${
					inactive
						? "opacity-50 pointer-events-none"
						: "cursor-pointer hover:border-primary/50"
				}`}
				role="button"
				aria-label={`Upload ${type} logo`}
				aria-disabled={inactive}
				tabIndex={inactive ? -1 : 0}
				onKeyDown={(event) => {
					if (
						(event.key === "Enter" || event.key === " ") &&
						!inactive
					) {
						event.preventDefault();
						browse();
					}
				}}
				onDragEnter={(e) => handleDrag(e, true)}
				onDragLeave={(e) => handleDrag(e, false)}
				onDragOver={(e) => handleDrag(e, true)}
				onDrop={(e) => {
					handleDrag(e, false);
					upload(e.dataTransfer.files?.[0]);
				}}
				onClick={() => {
					if (!locked) browse();
				}}
			>
				<input
					id={inputId}
					type="file"
					accept="image/png,image/jpeg,image/svg+xml"
					onChange={(e) => upload(e.target.files?.[0])}
					className="hidden"
				/>
				{url ? (
					<div className="flex flex-col items-center gap-3 w-full">
						<img
							src={url}
							alt={`${name} logo`}
							className={imageClassName}
						/>
						<p className="text-xs text-muted-foreground">
							Click or drag to replace
						</p>
					</div>
				) : (
					<div className="flex flex-col items-center gap-2 text-center">
						<Upload className="h-10 w-10 text-muted-foreground" />
						<p className="text-sm font-medium">
							Drop {type} logo here
						</p>
						<p className="text-xs text-muted-foreground">
							or click to browse
						</p>
					</div>
				)}
				{logoUpload.isPending && (
					<div className="absolute inset-0 flex items-center justify-center bg-background/50 rounded-lg">
						<Loader2 className="h-8 w-8 animate-spin motion-reduce:animate-none" />
					</div>
				)}
			</div>
		</div>
	);
}
