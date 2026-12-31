import { useEffect, useRef, useState } from "react";
import { Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

interface PemFileInputProps {
	id: string;
	label: string;
	disabled?: boolean;
	configured?: boolean;
	onChange: (pem: string) => void;
	onIssue: (issue: string | null) => void;
	onRemove?: () => void;
}

export function PemFileInput({
	id,
	label,
	disabled,
	configured,
	onChange,
	onIssue,
	onRemove,
}: PemFileInputProps) {
	const input = useRef<HTMLInputElement>(null);
	const reader = useRef<FileReader | null>(null);
	const [filename, setFilename] = useState("");
	const [error, setError] = useState<string | null>(null);
	const [reading, setReading] = useState(false);
	useEffect(
		() => () => {
			reader.current?.abort();
		},
		[],
	);

	const readFile = (file?: File) => {
		if (!file || disabled) return;
		reader.current?.abort();
		setError(null);
		if (file.size > 64 * 1024) {
			const message = "Choose a PEM file smaller than 64 KB.";
			setError(message);
			onIssue(message);
			setReading(false);
			return;
		}
		setReading(true);
		onIssue("Wait for the PEM file to finish loading.");
		const nextReader = new FileReader();
		reader.current = nextReader;
		nextReader.onload = () => {
			if (reader.current !== nextReader) return;
			const pem = String(nextReader.result ?? "");
			if (!pem.includes("-----BEGIN ")) {
				const message =
					"Choose a PEM file with a certificate or private key.";
				setError(message);
				onIssue(message);
			} else {
				setFilename(file.name);
				onChange(pem);
				onIssue(null);
			}
			setReading(false);
		};
		nextReader.onerror = () => {
			if (reader.current !== nextReader) return;
			const message = "Could not read this file. Choose it again.";
			setError(message);
			onIssue(message);
			setReading(false);
		};
		nextReader.readAsText(file);
	};

	return (
		<div className="space-y-2">
			<Label htmlFor={id}>{label}</Label>
			<div
				className="space-y-2 rounded-[var(--bf-radius-control)] border border-dashed border-border bg-muted/20 p-4"
				onDragOver={(event) => event.preventDefault()}
				onDrop={(event) => {
					event.preventDefault();
					readFile(event.dataTransfer.files[0]);
				}}
			>
				<Input
					ref={input}
					id={id}
					type="file"
					accept=".pem,.key,.crt,.cer"
					className="sr-only"
					tabIndex={-1}
					disabled={disabled}
					aria-describedby={`${id}-status`}
					aria-invalid={!!error}
					onChange={(event) => {
						readFile(event.target.files?.[0]);
						event.target.value = "";
					}}
				/>
				<p
					id={`${id}-status`}
					className="break-all text-sm"
					role="status"
				>
					{reading
						? "Reading file…"
						: filename ||
							(configured
								? "A credential is already configured. Upload a file to replace it."
								: "Drop a PEM file here, or choose a file.")}
				</p>
				<Button
					type="button"
					variant="outline"
					className="h-11"
					disabled={disabled || reading}
					onClick={() => input.current?.click()}
				>
					<Upload className="size-4" aria-hidden="true" /> Choose{" "}
					{label.replace(" *", "")}
				</Button>
				{onRemove && (configured || filename) && (
					<Button
						type="button"
						variant="ghost"
						disabled={disabled}
						onClick={() => {
							reader.current?.abort();
							reader.current = null;
							setFilename("");
							setError(null);
							setReading(false);
							if (input.current) input.current.value = "";
							onIssue(null);
							onRemove();
						}}
					>
						Remove Certificate
					</Button>
				)}
				<p className="text-xs text-muted-foreground">
					PEM format, up to 64 KB. File contents are never displayed.
				</p>
			</div>
			{error && (
				<p role="alert" className="text-sm text-destructive">
					{error}
				</p>
			)}
		</div>
	);
}
