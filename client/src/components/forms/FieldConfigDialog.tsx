import { useBifrostMonacoTheme } from "@/hooks/useBifrostMonacoTheme";
import { useRef, useState } from "react";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import Editor from "@monaco-editor/react";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogFooter,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { Combobox } from "@/components/ui/combobox";
import {
	ExpressionEditor,
	validateExpression,
} from "@/components/ui/expression-editor";
import { ContextViewer } from "@/components/ui/context-viewer";
import {
	Sheet,
	SheetContent,
	SheetHeader,
	SheetTitle,
	SheetDescription,
} from "@/components/ui/sheet";
import { AlertCircle, PanelRightOpen } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import type {
	FormField,
	FormFieldType,
	DataProviderInputConfig,
} from "@/lib/client-types";

import { useDataProviders, type DataProvider } from "@/services/dataProviders";
import { OptionsEditor } from "./OptionsEditor";
import { DataProviderInputsConfig } from "./DataProviderInputsConfig";

interface FieldConfigDialogProps {
	field?: FormField | undefined;
	open: boolean;
	onClose: () => void;
	onSave: (field: FormField) => void;
	defaultType?: string;
	workflowInputData?: {
		name: string;
		required: boolean;
		helpText?: string;
		dataProvider?: string;
	};
	isWorkflowInput?: boolean;
	allFieldNames?: string[];
	previewContext?: {
		workflow: Record<string, unknown>;
		query: Record<string, string>;
		field: Record<string, unknown>;
	};
}

export function FieldConfigDialog({
	field,
	open,
	onClose,
	onSave,
	defaultType,
	workflowInputData,
	isWorkflowInput,
	allFieldNames = [],
	previewContext,
}: FieldConfigDialogProps) {
	// Fetch data providers from separate endpoint
	const { data: dataProvidersResponse, isLoading: isLoadingDataProviders } =
		useDataProviders();
	const dataProviders = Array.isArray(dataProvidersResponse)
		? dataProvidersResponse
		: [];

	// Helper function to generate a nice label from field name
	const generateLabelFromName = (fieldName: string): string => {
		return fieldName
			.replace(/_/g, " ")
			.replace(/\b\w/g, (l) => l.toUpperCase());
	};

	return (
		<Dialog open={open} onOpenChange={onClose}>
			<FieldConfigDialogContent
				key={`${field?.name || workflowInputData?.name || "new"}:${defaultType ?? "text"}:${open}`}
				field={field}
				defaultType={defaultType}
				workflowInputData={workflowInputData}
				isWorkflowInput={isWorkflowInput}
				allFieldNames={allFieldNames}
				previewContext={previewContext}
				dataProviders={dataProviders}
				isLoadingDataProviders={isLoadingDataProviders}
				generateLabelFromName={generateLabelFromName}
				onClose={onClose}
				onSave={onSave}
			/>
		</Dialog>
	);
}

function FieldConfigDialogContent({
	field,
	defaultType,
	workflowInputData,
	isWorkflowInput,
	allFieldNames,
	previewContext,
	dataProviders,
	isLoadingDataProviders,
	generateLabelFromName,
	onClose,
	onSave,
}: Omit<FieldConfigDialogProps, "open"> & {
	dataProviders: DataProvider[];
	isLoadingDataProviders: boolean;
	generateLabelFromName: (name: string) => string;
}) {
	const monacoAppearance = useBifrostMonacoTheme();
	// Initialize state based on props - these won't trigger effect warnings
	// because each dialog opening and palette type gets a fresh keyed editor.
	const [name, setName] = useState(
		() => field?.name ?? workflowInputData?.name ?? "",
	);
	const [label, setLabel] = useState(
		() =>
			field?.label ??
			(workflowInputData?.name
				? generateLabelFromName(workflowInputData.name)
				: ""),
	);
	const [type, setType] = useState<FormFieldType>(
		() => field?.type ?? (defaultType as FormFieldType) ?? "text",
	);
	const [required, setRequired] = useState(
		() => field?.required ?? workflowInputData?.required ?? false,
	);
	const [placeholder, setPlaceholder] = useState(
		() => field?.placeholder ?? "",
	);
	const [helpText, setHelpText] = useState(
		() => field?.help_text ?? workflowInputData?.helpText ?? "",
	);
	const [defaultValue, setDefaultValue] = useState<string | boolean>(() => {
		if (field?.default_value === undefined || field?.default_value === null)
			return (field?.type ?? (defaultType as FormFieldType) ?? "text") ===
				"checkbox"
				? false
				: "";
		// Checkbox fields: coerce to boolean
		if (
			(field?.type ?? (defaultType as FormFieldType) ?? "text") ===
			"checkbox"
		)
			return Boolean(field.default_value);
		return String(field.default_value);
	});
	const [dataProvider, setDataProvider] = useState<string | undefined>(
		() =>
			field?.data_provider_id ??
			workflowInputData?.dataProvider ??
			undefined,
	);
	const [labelWasAutoGenerated, setLabelWasAutoGenerated] = useState(
		() => !field && (workflowInputData?.name ? true : false),
	);

	// NEW MVP field states
	const [visibilityExpression, setVisibilityExpression] = useState(
		() => field?.visibility_expression ?? "",
	);
	const [content, setContent] = useState(() => field?.content ?? "");
	const [options, setOptions] = useState<
		Array<{ label: string; value: string }>
	>(() => (field?.options as Array<{ label: string; value: string }>) ?? []);
	const [allowedTypes, setAllowedTypes] = useState(
		() => field?.allowed_types?.join(", ") ?? "",
	);
	const [multiple, setMultiple] = useState(() => field?.multiple ?? false);
	const [maxSizeMB, setMaxSizeMB] = useState(
		() => field?.max_size_mb?.toString() ?? "",
	);
	const [allowAsQueryParam, setAllowAsQueryParam] = useState(
		() => field?.allow_as_query_param ?? false,
	);
	const [expressionValidationError, setExpressionValidationError] = useState<
		string | null
	>(null);
	const [showContextSidebar, setShowContextSidebar] = useState(false);
	const contextTriggerRef = useRef<HTMLButtonElement>(null);
	const isNarrow = useMediaQuery("(max-width: 1023px)");

	// Data Provider Inputs (T038 - User Story 1)
	const [dataProviderInputs, setDataProviderInputs] = useState<
		Record<string, DataProviderInputConfig>
	>(
		() =>
			(field?.data_provider_inputs as Record<
				string,
				DataProviderInputConfig
			>) ?? {},
	);

	// Validate field name follows Python variable conventions
	const validateFieldName = (value: string): boolean => {
		// Must start with letter or underscore
		// Can contain letters, numbers, underscores
		// Cannot be a Python keyword
		const pythonKeywords = [
			"False",
			"None",
			"True",
			"and",
			"as",
			"assert",
			"async",
			"await",
			"break",
			"class",
			"continue",
			"def",
			"del",
			"elif",
			"else",
			"except",
			"finally",
			"for",
			"from",
			"global",
			"if",
			"import",
			"in",
			"is",
			"lambda",
			"nonlocal",
			"not",
			"or",
			"pass",
			"raise",
			"return",
			"try",
			"while",
			"with",
			"yield",
		];

		// Check regex pattern
		const validPattern = /^[a-zA-Z_][a-zA-Z0-9_]*$/;
		if (!validPattern.test(value)) {
			return false;
		}

		// Check if it's a Python keyword
		if (pythonKeywords.includes(value)) {
			return false;
		}

		return true;
	};

	const handleFieldNameChange = (value: string) => {
		// Convert spaces to underscores automatically
		const sanitized = value.replace(/\s+/g, "_").toLowerCase();
		setName(sanitized);

		// Auto-generate label if it was previously auto-generated or empty
		if (
			labelWasAutoGenerated ||
			label === "" ||
			label === generateLabelFromName(name)
		) {
			setLabel(generateLabelFromName(sanitized));
			setLabelWasAutoGenerated(true);
		}
	};

	const handleLabelChange = (value: string) => {
		setLabel(value);
		// Mark that the user manually edited the label
		setLabelWasAutoGenerated(false);
	};

	const isFieldNameValid = name === "" || validateFieldName(name);

	const handleSave = () => {
		if (!isFieldNameValid) {
			return;
		}

		// Validate visibility expression if provided
		if (visibilityExpression.trim()) {
			const validation = validateExpression(visibilityExpression);
			if (!validation.isValid) {
				setExpressionValidationError(
					validation.error || "Invalid expression",
				);
				return;
			}
		}
		setExpressionValidationError(null);

		// Filter out empty options (both label and value must have content)
		const filteredOptions = options.filter(
			(opt) => opt.label.trim() && opt.value.trim(),
		);
		const parsedOptions =
			filteredOptions.length > 0 ? filteredOptions : null;

		// Parse allowed types if provided
		const parsedAllowedTypes = allowedTypes.trim()
			? allowedTypes
					.split(",")
					.map((t) => t.trim())
					.filter(Boolean)
			: null;

		// Parse max size
		const parsedMaxSize = maxSizeMB.trim() ? parseInt(maxSizeMB) : null;

		const newField: FormField = {
			// Settings this dialog does not show, such as auto_fill, must survive.
			...field,
			name,
			label,
			type,
			required,
			data_provider_id: dataProvider ?? null,
			default_value:
				type === "checkbox"
					? (defaultValue as boolean)
					: defaultValue !== ""
						? defaultValue
						: null,
			placeholder: placeholder || null,
			help_text: helpText || null,
			// NEW MVP fields
			visibility_expression: visibilityExpression.trim() || null,
			content: content.trim() || null,
			options: parsedOptions,
			allowed_types: parsedAllowedTypes,
			multiple: type === "file" ? multiple : null,
			max_size_mb: parsedMaxSize,
			allow_as_query_param: allowAsQueryParam || null,
			// Data Provider Inputs (T038 - User Story 1)
			data_provider_inputs:
				Object.keys(dataProviderInputs).length > 0
					? dataProviderInputs
					: null,
		};
		onSave(newField);
	};

	const isSaveDisabled = !name || !label || !isFieldNameValid;

	// Use provided preview context or fall back to default examples
	const displayContext = previewContext || {
		workflow: {
			user_id: "user-123",
			user_email: "user@example.com",
			organization_id: null,
		},
		query: {},
		field: {},
	};

	return (
		<DialogContent className="w-[calc(100vw-1rem)] max-h-[90dvh] overflow-hidden p-0 sm:w-[calc(100vw-2rem)] sm:max-w-[1200px]">
			<div className="flex h-full max-h-[90dvh] flex-col lg:flex-row">
				{/* Main content area */}
				<div className="flex min-h-0 min-w-0 flex-1 flex-col p-4 sm:p-6 [&_input]:min-h-11 [&_button:not([role=switch]):not([role=checkbox])]:min-h-11">
					<DialogHeader className="shrink-0">
						<div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
							<div>
								<DialogTitle>
									{field ? "Edit Field" : "Add Field"}
								</DialogTitle>
								<DialogDescription>
									Configure the field properties and
									validation
								</DialogDescription>
							</div>
							{/* Context toggle button - only visible on small screens */}
							<Button
								variant="outline"
								size="sm"
								className="self-start lg:hidden"
								ref={contextTriggerRef}
								onClick={() => setShowContextSidebar(true)}
							>
								<PanelRightOpen className="h-4 w-4 mr-2" />
								Context
							</Button>
						</div>
					</DialogHeader>

					{expressionValidationError && (
						<Alert variant="destructive" className="mt-4">
							<AlertCircle className="h-4 w-4" />
							<AlertDescription>
								<strong>Invalid Visibility Expression:</strong>{" "}
								{expressionValidationError}
							</AlertDescription>
						</Alert>
					)}

					{/* Field configuration form */}
					<div className="mt-4 min-h-0 overflow-y-auto space-y-4">
						<div className="grid grid-cols-1 gap-4 md:grid-cols-2">
							<div className="space-y-2">
								<Label htmlFor="fieldName">
									Field Name *
									{isWorkflowInput && (
										<Badge
											variant="secondary"
											className="ml-2 text-xs"
										>
											From Workflow
										</Badge>
									)}
								</Label>
								<Input
									id="fieldName"
									placeholder="first_name"
									value={name}
									onChange={(e) =>
										handleFieldNameChange(e.target.value)
									}
									className={`font-mono ${!isFieldNameValid ? "border-destructive" : ""}`}
									readOnly={isWorkflowInput}
									disabled={isWorkflowInput}
								/>
								{!isFieldNameValid && name !== "" ? (
									<p className="text-xs text-destructive">
										Must start with letter/underscore,
										contain only
										letters/numbers/underscores, and not be
										a Python keyword
									</p>
								) : isWorkflowInput ? (
									<p className="text-xs text-muted-foreground">
										This field name is defined by the
										workflow and cannot be changed
									</p>
								) : (
									<p className="text-xs text-muted-foreground">
										Used as the parameter name (spaces
										converted to underscores)
									</p>
								)}
							</div>

							<div className="space-y-2">
								<Label htmlFor="fieldLabel">
									Label *
									{labelWasAutoGenerated && (
										<span className="ml-2 text-xs font-normal text-muted-foreground">
											(auto-generated)
										</span>
									)}
								</Label>
								<Input
									id="fieldLabel"
									placeholder="First Name"
									value={label}
									onChange={(e) =>
										handleLabelChange(e.target.value)
									}
								/>
								<p className="text-xs text-muted-foreground">
									Displayed to the user
									{labelWasAutoGenerated &&
										" - edit to customize"}
								</p>
							</div>
						</div>

						<div className="space-y-4">
							<div className="grid grid-cols-1 gap-4 md:grid-cols-2">
								<div className="space-y-2">
									<Label htmlFor="fieldType">
										Field Type
									</Label>
									<Select
										value={type}
										onValueChange={(v) => {
											const newType = v as FormFieldType;
											const prevType = type;
											setType(newType);
											// Reset default value when switching to/from checkbox
											if (
												newType === "checkbox" &&
												typeof defaultValue !==
													"boolean"
											) {
												setDefaultValue(false);
											} else if (
												newType !== "checkbox" &&
												typeof defaultValue ===
													"boolean"
											) {
												setDefaultValue("");
											}
											// Reset default value when switching into or out of
											// multi_select (comma-separated list won't map
											// cleanly to/from a single-value string).
											if (
												(newType === "multi_select" ||
													prevType ===
														"multi_select") &&
												newType !== prevType
											) {
												setDefaultValue(
													newType === "checkbox"
														? false
														: "",
												);
											}
										}}
									>
										<SelectTrigger id="fieldType">
											<SelectValue />
										</SelectTrigger>
										<SelectContent>
											<SelectItem value="text">
												Text
											</SelectItem>
											<SelectItem value="email">
												Email
											</SelectItem>
											<SelectItem value="number">
												Number
											</SelectItem>
											<SelectItem value="select">
												Select (Dropdown)
											</SelectItem>
											<SelectItem value="multi_select">
												Multi-select (Dropdown)
											</SelectItem>
											<SelectItem value="checkbox">
												Checkbox
											</SelectItem>
											<SelectItem value="textarea">
												Textarea
											</SelectItem>
											<SelectItem value="radio">
												Radio Buttons
											</SelectItem>
											<SelectItem value="datetime">
												Date & Time
											</SelectItem>
											<SelectItem value="markdown">
												Markdown Content
											</SelectItem>
											<SelectItem value="html">
												HTML Content
											</SelectItem>
											<SelectItem value="file">
												File Upload
											</SelectItem>
										</SelectContent>
									</Select>
								</div>

								<div className="space-y-2">
									<Label>Required</Label>
									<div className="flex gap-2 pt-2">
										<Button
											type="button"
											variant="outline"
											aria-pressed={required}
											onClick={() => setRequired(true)}
											className="min-h-11 flex-1 aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary"
										>
											Required
										</Button>
										<Button
											type="button"
											variant="outline"
											aria-pressed={!required}
											onClick={() => setRequired(false)}
											className="min-h-11 flex-1 aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary"
										>
											Optional
										</Button>
									</div>
								</div>
							</div>

							<div className="space-y-2">
								<div className="flex items-center gap-2">
									<Switch
										id="allowAsQueryParam"
										checked={allowAsQueryParam}
										onCheckedChange={(checked) =>
											setAllowAsQueryParam(
												checked as boolean,
											)
										}
									/>
									<Label
										htmlFor="allowAsQueryParam"
										className="cursor-pointer"
									>
										Allow as Query Parameter
									</Label>
								</div>
								<p className="text-xs text-muted-foreground">
									When enabled, this field's value can be
									pre-filled from URL query parameters (e.g.,
									?{name}=value)
								</p>
							</div>

							{(isWorkflowInput ||
								type === "select" ||
								type === "multi_select" ||
								dataProvider) && (
								<div className="space-y-2">
									<Label htmlFor="dataProvider">
										Data Provider (Optional)
									</Label>
									<Combobox
										id="dataProvider"
										options={[
											{
												label: "None (Static options)",
												value: "__none__",
											},
											...dataProviders.map(
												(provider: DataProvider) => ({
													label: provider.name,
													value:
														provider.id ??
														provider.name,
												}),
											),
										]}
										value={dataProvider || "__none__"}
										onValueChange={(v) =>
											setDataProvider(
												v === "__none__"
													? undefined
													: v,
											)
										}
										placeholder={
											isLoadingDataProviders
												? "Loading providers..."
												: "Select a data provider..."
										}
										searchPlaceholder="Search data providers..."
										emptyText="No data providers found"
										isLoading={isLoadingDataProviders}
										disabled={isLoadingDataProviders}
										className="font-mono"
									/>
									{isWorkflowInput ? (
										<p className="text-xs text-muted-foreground">
											Workflow inputs can use data
											providers with any field type
										</p>
									) : (
										<p className="text-xs text-muted-foreground">
											Data provider to populate dropdown
											options dynamically
										</p>
									)}
								</div>
							)}

							{/* Data Provider Inputs Configuration (T038-T075 - User Stories 1-3) */}
							{dataProvider &&
								dataProviders.find(
									(p: DataProvider) =>
										(p.id ?? p.name) === dataProvider,
								) && (
									<DataProviderInputsConfig
										provider={dataProviders.find(
											(p: DataProvider) =>
												(p.id ?? p.name) ===
												dataProvider,
										)!}
										inputs={dataProviderInputs}
										onChange={setDataProviderInputs}
										availableFields={(
											allFieldNames ?? []
										).filter((n) => n !== name)}
									/>
								)}
						</div>

						{/* Hide placeholder, default value, and help text for markdown/html content types */}
						{type !== "markdown" && type !== "html" && (
							<>
								<div className="space-y-2">
									<Label htmlFor="defaultValue">
										Default Value
									</Label>
									{type === "checkbox" ? (
										<div className="flex items-center gap-2 pt-1">
											<Switch
												id="defaultValue"
												checked={defaultValue === true}
												onCheckedChange={(checked) =>
													setDefaultValue(
														checked === true,
													)
												}
											/>
											<Label
												htmlFor="defaultValue"
												className="cursor-pointer text-sm font-normal"
											>
												{defaultValue
													? "Checked by default"
													: "Unchecked by default"}
											</Label>
										</div>
									) : (
										<Input
											id="defaultValue"
											placeholder="Optional default value..."
											value={defaultValue as string}
											onChange={(e) =>
												setDefaultValue(e.target.value)
											}
										/>
									)}
								</div>

								<div className="grid grid-cols-1 gap-4 md:grid-cols-2">
									<div className="space-y-2">
										<Label htmlFor="placeholder">
											Placeholder
										</Label>
										<Input
											id="placeholder"
											placeholder="Enter a placeholder..."
											value={placeholder}
											onChange={(e) =>
												setPlaceholder(e.target.value)
											}
										/>
									</div>

									<div className="space-y-2">
										<Label htmlFor="helpText">
											Help Text
										</Label>
										<Input
											id="helpText"
											placeholder="Additional help text..."
											value={helpText}
											onChange={(e) =>
												setHelpText(e.target.value)
											}
										/>
									</div>
								</div>
							</>
						)}

						{/* Visibility Expression */}
						<ExpressionEditor
							label="Visibility Expression (Optional)"
							value={visibilityExpression}
							onChange={setVisibilityExpression}
							exampleFieldName={name || "field_name"}
						/>

						{/* Content field for Markdown/HTML types */}
						{type === "markdown" && (
							<div className="space-y-2">
								<Label htmlFor="content">
									Markdown Content
								</Label>
								<Textarea
									id="content"
									placeholder="# Heading\n\nYour markdown content..."
									value={content}
									onChange={(e) => setContent(e.target.value)}
									className="font-mono text-sm"
									rows={6}
								/>
								<p className="text-xs text-muted-foreground">
									Static markdown content to display in the
									form
								</p>
							</div>
						)}

						{/* Monaco Editor for HTML/JSX */}
						{type === "html" && (
							<div className="space-y-2">
								<Label htmlFor="content">
									HTML/JSX Template
								</Label>
								<div className="overflow-hidden rounded-md ring-1 ring-foreground/5">
									<div className="px-3">
										<Editor
											height="120px"
											defaultLanguage="html"
											language="html"
											value={content}
											onChange={(value) =>
												setContent(value || "")
											}
											{...monacoAppearance}
											options={{
												minimap: { enabled: false },
												...monacoAppearance.options,
												ariaLabel: "HTML content",
												lineNumbers: "on",
												scrollBeyondLastLine: false,
												wordWrap: "on",
												tabSize: 2,
												formatOnPaste: true,
												formatOnType: true,
												padding: {
													top: 8,
													bottom: 8,
												},
											}}
										/>
									</div>
								</div>
							</div>
						)}

						{/* Options for Radio, Select, and Multi-select (dropdown) types */}
						{(type === "radio" ||
							((type === "select" || type === "multi_select") &&
								!dataProvider)) && (
							<OptionsEditor
								options={options}
								onChange={setOptions}
								label={
									type === "radio"
										? "Radio Options"
										: type === "multi_select"
											? "Multi-select Options"
											: "Dropdown Options"
								}
								helpText="Add options for users to choose from. Label is what users see, value is what gets stored."
							/>
						)}

						{/* File upload configuration */}
						{type === "file" && (
							<>
								<div className="space-y-2">
									<Label htmlFor="allowedTypes">
										Allowed File Types (Optional)
									</Label>
									<Input
										id="allowedTypes"
										placeholder="image/png, image/jpeg, application/pdf"
										value={allowedTypes}
										onChange={(e) =>
											setAllowedTypes(e.target.value)
										}
										className="font-mono text-sm"
									/>
									<p className="text-xs text-muted-foreground">
										Comma-separated MIME types. Leave empty
										to allow all file types.
									</p>
								</div>

								<div className="grid grid-cols-1 gap-4 md:grid-cols-2">
									<div className="space-y-2">
										<Label htmlFor="maxSizeMB">
											Max File Size (MB)
										</Label>
										<Input
											id="maxSizeMB"
											type="number"
											placeholder="10"
											value={maxSizeMB}
											onChange={(e) =>
												setMaxSizeMB(e.target.value)
											}
											min="1"
										/>
									</div>

									<div className="space-y-2">
										<Label>Multiple Files</Label>
										<div className="flex gap-2 pt-2">
											<Button
												type="button"
												variant="outline"
												aria-pressed={multiple}
												onClick={() =>
													setMultiple(true)
												}
												className="min-h-11 flex-1 aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary"
											>
												Yes
											</Button>
											<Button
												type="button"
												variant="outline"
												aria-pressed={!multiple}
												onClick={() =>
													setMultiple(false)
												}
												className="min-h-11 flex-1 aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary"
											>
												No
											</Button>
										</div>
									</div>
								</div>
							</>
						)}
					</div>

					<DialogFooter className="mt-4 shrink-0">
						<Button
							type="button"
							variant="outline"
							onClick={onClose}
						>
							Cancel
						</Button>
						<Button onClick={handleSave} disabled={isSaveDisabled}>
							{field ? "Update Field" : "Add Field"}
						</Button>
					</DialogFooter>
				</div>

				{/* Right sidebar: Context viewer - always visible on lg+ screens */}
				<div className="hidden lg:flex lg:w-80 xl:w-96 flex-col border-l bg-muted/30">
					<div className="p-4 border-b bg-background">
						<h3 className="text-sm font-semibold">
							Context & Helpers
						</h3>
						<p className="text-xs text-muted-foreground mt-1">
							Tools and context for building dynamic forms
						</p>
					</div>
					<div className="flex-1 overflow-y-auto p-4 space-y-6">
						{/* Visibility Expression Help */}
						<div className="space-y-2">
							<h4 className="text-sm font-semibold">
								Visibility Expression
							</h4>
							<p className="text-xs text-muted-foreground">
								Control when this field appears based on other
								field values or context.
							</p>
							<div className="space-y-2">
								<p className="text-xs font-medium">Examples:</p>
								<div className="space-y-2">
									<div>
										<code className="block rounded-md bg-muted p-2 text-xs ring-1 ring-foreground/5">
											context.field.country === "US"
										</code>
										<p className="text-xs text-muted-foreground mt-1">
											Show only if country is US
										</p>
									</div>
									<div>
										<code className="block rounded-md bg-muted p-2 text-xs ring-1 ring-foreground/5">
											context.field.age &gt;= 18
										</code>
										<p className="text-xs text-muted-foreground mt-1">
											Show only if age 18 or older
										</p>
									</div>
									<div>
										<code className="block rounded-md bg-muted p-2 text-xs ring-1 ring-foreground/5">
											context.workflow.is_admin === true
										</code>
										<p className="text-xs text-muted-foreground mt-1">
											Show only for admin users
										</p>
									</div>
								</div>
							</div>
						</div>

						{/* HTML/JSX Examples - only show when HTML type is selected */}
						{type === "html" && (
							<div className="space-y-2">
								<h4 className="text-sm font-semibold">
									JSX Template Examples
								</h4>
								<div className="space-y-3">
									<div>
										<p className="text-xs text-muted-foreground mb-2">
											Basic usage:
										</p>
										<code className="block rounded-md bg-muted p-2 text-xs ring-1 ring-foreground/5">
											{
												"<div>\n  <p>User: {context.workflow.user_email}</p>\n</div>"
											}
										</code>
									</div>
									<div>
										<p className="text-xs text-muted-foreground mb-2">
											Mapping arrays:
										</p>
										<code className="block rounded-md bg-muted p-2 text-xs ring-1 ring-foreground/5">
											{
												"{context.workflow.items?.map((item, i) =>\n  <div key={i}>{item.name}</div>\n)}"
											}
										</code>
									</div>
									<div>
										<p className="text-xs text-muted-foreground mb-2">
											Use className for styling:
										</p>
										<code className="block rounded-md bg-muted p-2 text-xs ring-1 ring-foreground/5">
											{
												'<div className="text-lg font-bold">\n  Content\n</div>'
											}
										</code>
									</div>
								</div>
							</div>
						)}

						{/* Available Context */}
						<div className="space-y-2">
							<h4 className="text-sm font-semibold">
								Available Context
							</h4>
							<p className="text-xs text-muted-foreground">
								Preview based on your current session. Actual
								runtime values may differ.
							</p>
							<ContextViewer
								context={displayContext}
								maxHeight="none"
								fieldNames={allFieldNames}
							/>
						</div>
					</div>
				</div>

				{/* Mobile/tablet slideout sidebar */}
				<Sheet
					open={showContextSidebar && isNarrow}
					onOpenChange={setShowContextSidebar}
				>
					<SheetContent
						className="w-[calc(100vw-1rem)] max-w-80 sm:max-w-80"
						onCloseAutoFocus={(event) => {
							event.preventDefault();
							contextTriggerRef.current?.focus();
						}}
					>
						<SheetHeader>
							<SheetTitle>Context & Helpers</SheetTitle>
							<SheetDescription>
								Tools and context for building forms
							</SheetDescription>
						</SheetHeader>
						<div className="flex-1 overflow-y-auto p-4 space-y-6">
							{/* Visibility Expression Help */}
							<div className="space-y-2">
								<h4 className="text-sm font-semibold">
									Visibility Expression
								</h4>
								<p className="text-xs text-muted-foreground">
									Control when this field appears based on
									other field values or context.
								</p>
								<div className="space-y-2">
									<p className="text-xs font-medium">
										Examples:
									</p>
									<div className="space-y-2">
										<div>
											<code className="block rounded-md bg-muted p-2 text-xs ring-1 ring-foreground/5">
												context.field.country === "US"
											</code>
											<p className="text-xs text-muted-foreground mt-1">
												Show only if country is US
											</p>
										</div>
										<div>
											<code className="block rounded-md bg-muted p-2 text-xs ring-1 ring-foreground/5">
												context.field.age &gt;= 18
											</code>
											<p className="text-xs text-muted-foreground mt-1">
												Show only if age 18 or older
											</p>
										</div>
										<div>
											<code className="block rounded-md bg-muted p-2 text-xs ring-1 ring-foreground/5">
												context.workflow.is_admin ===
												true
											</code>
											<p className="text-xs text-muted-foreground mt-1">
												Show only for admin users
											</p>
										</div>
									</div>
								</div>
							</div>

							{/* HTML/JSX Examples */}
							{type === "html" && (
								<div className="space-y-2">
									<h4 className="text-sm font-semibold">
										JSX Template Examples
									</h4>
									<div className="space-y-3">
										<div>
											<p className="text-xs text-muted-foreground mb-2">
												Basic usage:
											</p>
											<code className="block rounded-md bg-muted p-2 text-xs ring-1 ring-foreground/5">
												{
													"<div>\n  <p>User: {context.workflow.user_email}</p>\n</div>"
												}
											</code>
										</div>
										<div>
											<p className="text-xs text-muted-foreground mb-2">
												Mapping arrays:
											</p>
											<code className="block rounded-md bg-muted p-2 text-xs ring-1 ring-foreground/5">
												{
													"{context.workflow.items?.map((item, i) =>\n  <div key={i}>{item.name}</div>\n)}"
												}
											</code>
										</div>
										<div>
											<p className="text-xs text-muted-foreground mb-2">
												Use className for styling:
											</p>
											<code className="block rounded-md bg-muted p-2 text-xs ring-1 ring-foreground/5">
												{
													'<div className="text-lg font-bold">\n  Content\n</div>'
												}
											</code>
										</div>
									</div>
								</div>
							)}

							{/* Available Context */}
							<div className="space-y-2">
								<h4 className="text-sm font-semibold">
									Available Context
								</h4>
								<p className="text-xs text-muted-foreground">
									Preview based on your current session.
								</p>
								<ContextViewer
									context={displayContext}
									maxHeight="none"
									fieldNames={allFieldNames}
								/>
							</div>
						</div>
					</SheetContent>
				</Sheet>
			</div>
		</DialogContent>
	);
}
