import { useEffect, useRef, useState } from "react";
import { CloudUpload, FileCheck2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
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
	const [dragging, setDragging] = useState(false);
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

	const populated = Boolean(configured || filename);
	const title = label.replace(" *", "");
	const Icon = populated && !dragging ? FileCheck2 : CloudUpload;

	return (
		<div className="min-w-0 space-y-2">
			<div className="flex h-7 items-center justify-between gap-2">
				<Label htmlFor={id}>{label}</Label>
				{onRemove && populated && (
					<Button
						type="button"
						variant="ghost"
						size="xs"
						aria-label="Remove Certificate"
						disabled={disabled}
						onClick={() => {
							reader.current?.abort();
							reader.current = null;
							setFilename("");
							setError(null);
							setReading(false);
							onIssue(null);
							onRemove();
						}}
					>
						Remove
					</Button>
				)}
			</div>
			<input
				ref={input}
				id={id}
				type="file"
				accept=".pem,.key,.crt,.cer"
				hidden
				disabled={disabled}
				onChange={(event) => {
					readFile(event.target.files?.[0]);
					event.target.value = "";
				}}
			/>
			<button
				type="button"
				aria-label={`${populated ? "Replace" : "Choose"} ${title}`}
				aria-describedby={`${id}-status`}
				aria-invalid={!!error}
				disabled={disabled || reading}
				className={cn(
					"flex h-32 w-full cursor-pointer flex-col items-center justify-center gap-1.5 rounded-lg border-2 border-dashed px-3 text-center transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:cursor-default disabled:opacity-60 [&>*]:pointer-events-none",
					dragging
						? "border-primary bg-primary/10"
						: "border-muted-foreground/40 bg-muted/20 enabled:hover:border-primary enabled:hover:bg-primary/5",
					error && !dragging && "border-destructive",
				)}
				onClick={() => input.current?.click()}
				onDragOver={(event) => {
					event.preventDefault();
					if (disabled || reading) return;
					event.dataTransfer.dropEffect = "copy";
					setDragging(true);
				}}
				onDragLeave={() => setDragging(false)}
				onDrop={(event) => {
					event.preventDefault();
					setDragging(false);
					if (!reading) readFile(event.dataTransfer.files[0]);
				}}
			>
				<Icon className="size-6 text-primary" aria-hidden="true" />
				<span
					id={`${id}-status`}
					role="status"
					className="max-w-full truncate text-sm font-medium"
				>
					{dragging
						? "Drop file here"
						: reading
							? "Reading file…"
							: filename ||
								(configured
									? `${title} Saved`
									: "Drop a PEM file here")}
				</span>
				<span className="text-xs text-muted-foreground">
					{populated ? "Drop a replacement or " : "or "}
					<span className="text-primary underline underline-offset-2">
						browse files
					</span>
				</span>
			</button>
			{error && (
				<p role="alert" className="text-sm text-destructive">
					{error}
				</p>
			)}
		</div>
	);
}
