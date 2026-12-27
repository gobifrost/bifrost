import { useId } from "react";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { SettingsGroup, ShareSection } from "./ShareSection";

export type EmbedTheme = "light" | "dark" | "system";

interface FormEmbedOptionsProps {
	theme: EmbedTheme;
	headerVisible: boolean;
	transparent: boolean;
	onTheme: (theme: EmbedTheme) => void;
	onHeaderVisible: (visible: boolean) => void;
	onTransparent: (transparent: boolean) => void;
}

const rowClass = "flex min-h-14 items-center justify-between gap-4 px-[var(--bf-surface-pad)] py-2 text-sm";

export function FormEmbedOptions({ theme, headerVisible, transparent, onTheme, onHeaderVisible, onTransparent }: FormEmbedOptionsProps) {
	const id = useId();
	return (
		<ShareSection title="Appearance" description="These options only change the code you copy.">
			<SettingsGroup>
				<div className={rowClass}>
					<label htmlFor={`${id}-theme`}>Theme</label>
					<Select value={theme} onValueChange={value => onTheme(value as EmbedTheme)}>
						<SelectTrigger id={`${id}-theme`} className="min-h-11 w-36"><SelectValue /></SelectTrigger>
						<SelectContent>
							<SelectItem value="light" className="min-h-11">Light</SelectItem>
							<SelectItem value="dark" className="min-h-11">Dark</SelectItem>
							<SelectItem value="system" className="min-h-11">System</SelectItem>
						</SelectContent>
					</Select>
				</div>
				<label htmlFor={`${id}-header`} className={`${rowClass} cursor-pointer`}>
					<span className="min-w-0">Show Header<span aria-hidden="true" className="mt-1 block text-xs text-muted-foreground">{headerVisible ? "Shown" : "Hidden"}</span></span>
					<Switch id={`${id}-header`} checked={headerVisible} onCheckedChange={onHeaderVisible} className="shrink-0" />
				</label>
				<label htmlFor={`${id}-transparent`} className={`${rowClass} cursor-pointer`}>
					<span className="min-w-0">Transparent Background<span aria-hidden="true" className="mt-1 block text-xs text-muted-foreground">{transparent ? "Transparent" : "Solid"}</span></span>
					<Switch id={`${id}-transparent`} checked={transparent} onCheckedChange={onTransparent} className="shrink-0" />
				</label>
			</SettingsGroup>
		</ShareSection>
	);
}
