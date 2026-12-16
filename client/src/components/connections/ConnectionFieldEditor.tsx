import { Building2, Link2, Plus, Trash2, UserRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
	Select,
	SelectContent,
	SelectGroup,
	SelectItem,
	SelectLabel,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import type { components } from "@/lib/v1";

type ConnectionField = components["schemas"]["ConnectionField"];

interface ConnectionFieldEditorProps {
	fields: ConnectionField[];
	onChange: (fields: ConnectionField[]) => void;
	sourceIntegrations: string[];
	disabled?: boolean;
}

export function ConnectionFieldEditor({
	fields,
	onChange,
	sourceIntegrations,
	disabled = false,
}: ConnectionFieldEditorProps) {
	const updateField = (index: number, changes: Partial<ConnectionField>) => {
		onChange(
			fields.map((field, i) =>
				i === index ? { ...field, ...changes } : field,
			),
		);
	};

	return (
		<section
			aria-labelledby="connection-fields-heading"
			className="@container space-y-3"
		>
			<div className="flex items-center justify-between gap-3">
				<h3
					id="connection-fields-heading"
					className="text-sm font-semibold"
				>
					Connection Fields
				</h3>
				<Button
					type="button"
					variant="outline"
					size="sm"
					aria-label="Add Connection Field"
					disabled={disabled}
					onClick={() =>
						onChange([
							...fields,
							{
								key: "",
								label: "",
								managed: true,
								source_integration: null,
							},
						])
					}
				>
					<Plus aria-hidden /> Add Field
				</Button>
			</div>
			<p className="text-sm text-muted-foreground">
				Choose who supplies each value. Use the key in URLs as{" "}
				<code>{"{tenant_id}"}</code>. Keep secrets out of these fields.
			</p>
			<div className="divide-y @xl:divide-none @xl:space-y-2">
				{fields.map((field, index) => {
					const number = index + 1;
					const source = !field.managed
						? "personal"
						: field.source_integration
							? "mapping:" + field.source_integration
							: "organization";
					const sources = new Set(sourceIntegrations);
					if (field.source_integration)
						sources.add(field.source_integration);
					const caption = index
						? "text-xs text-muted-foreground @xl:sr-only"
						: "text-xs text-muted-foreground";
					return (
						<div
							key={index}
							className="grid grid-cols-2 items-end gap-3 py-3 first:pt-0 last:pb-0 @xl:grid-cols-[1fr_1fr_1.35fr] @xl:py-0"
						>
							<label className="grid min-w-0 gap-1.5">
								<span className={caption}>Label</span>
								<Input
									aria-label={`Connection field label ${number}`}
									value={field.label}
									onChange={(event) =>
										updateField(index, {
											label: event.target.value,
										})
									}
									disabled={disabled}
									placeholder="Tenant ID"
								/>
							</label>
							<label className="grid min-w-0 gap-1.5">
								<span className={caption}>Key</span>
								<Input
									aria-label={`Connection field key ${number}`}

									value={field.key}
									onChange={(event) =>
										updateField(index, {
											key: event.target.value,
										})
									}
									disabled={disabled}
									placeholder="tenant_id"
								/>
							</label>
							<div className="col-span-2 flex min-w-0 items-end gap-2 @xl:col-span-1">
								<div className="grid min-w-0 flex-1 gap-1.5">
									<span className={caption}>
										Value Source
									</span>
									<Select
										value={source}
										disabled={disabled}
										onValueChange={(value) =>
											updateField(index, {
												managed: value !== "personal",
												source_integration:
													value.startsWith("mapping:")
														? value.slice(
																"mapping:"
																	.length,
															)
														: null,
											})
										}
									>
										<SelectTrigger
											aria-label={`Value source ${number}`}
											className="w-full min-w-0"
										>
											<SelectValue />
										</SelectTrigger>
										<SelectContent position="popper">
											<SelectItem value="organization">
												<Building2 aria-hidden />
												Organization
											</SelectItem>
											<SelectItem value="personal">
												<UserRound aria-hidden />
												User at Sign-In
											</SelectItem>
											{sources.size > 0 && (
												<SelectGroup>
													<SelectLabel>
														Integration Mapping
													</SelectLabel>
													{[...sources].map(
														(name) => (
															<SelectItem
																key={name}
																value={
																	"mapping:" +
																	name
																}
															>
																<Link2
																	aria-hidden
																/>
																{name}
															</SelectItem>
														),
													)}
												</SelectGroup>
											)}
										</SelectContent>
									</Select>
								</div>
								<Button
									type="button"
									variant="ghost"
									size="icon"
									disabled={disabled}
									onClick={() =>
										onChange(
											fields.filter(
												(_, i) => i !== index,
											),
										)
									}
									aria-label={`Remove connection field ${number}`}
								>
									<Trash2
										className="text-muted-foreground"
										aria-hidden
									/>
								</Button>
							</div>
						</div>
					);
				})}
			</div>
		</section>
	);
}
