import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";

export function GitHubResourceSelect({
	id,
	value,
	placeholder,
	options,
	disabled,
	loading,
	onChange,
	onOpenChange,
}: {
	id: string;
	value: string;
	placeholder: string;
	options: { value: string; label?: string; detail?: string }[];
	disabled?: boolean;
	loading?: boolean;
	onChange: (value: string) => void;
	onOpenChange?: (open: boolean) => void;
}) {
	const selected = options.find((option) => option.value === value);
	return (
		<Select
			value={value}
			onValueChange={onChange}
			onOpenChange={onOpenChange}
			disabled={disabled || loading}
		>
			<SelectTrigger
				id={id}
				className="w-full min-w-0 data-[size=default]:h-11 md:data-[size=default]:h-[var(--bf-control-height)] [&_[data-slot=select-value]]:min-w-0"
				title={selected?.label ?? selected?.value}
			>
				<SelectValue placeholder={placeholder}>
					{selected && (
						<span className="truncate">
							{selected.label ?? selected.value}
						</span>
					)}
				</SelectValue>
			</SelectTrigger>
			<SelectContent className="max-w-[calc(100vw-2rem)]">
				{options.map((option) => (
					<SelectItem
						key={option.value}
						value={option.value}
						className="min-h-11 whitespace-normal [&>span:last-child]:min-w-0"
					>
						<span className="min-w-0 !block text-left [overflow-wrap:anywhere]">
							<span className="block">
								{option.label ?? option.value}
							</span>
							{option.detail && (
								<span className="block text-xs text-muted-foreground">
									{option.detail}
								</span>
							)}
						</span>
					</SelectItem>
				))}
			</SelectContent>
		</Select>
	);
}
