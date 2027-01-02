import { useEffect, useRef, useState } from "react";
import { CloudUpload, FileCheck2 } from "lucide-react";
import { AsnParser, AsnSerializer } from "@peculiar/asn1-schema";
import { Certificate } from "@peculiar/asn1-x509";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { OAuthFieldLabel } from "./OAuthFieldLabel";

function readPem(buffer: ArrayBuffer, certificate: boolean): string {
	const bytes = new Uint8Array(buffer);
	if (!certificate || bytes[0] !== 0x30)
		return new TextDecoder().decode(bytes);

	// Entra uses binary DER .cer downloads. Only convert one complete X.509
	// certificate. Never wrap arbitrary bytes as a public credential.
	const parsed = AsnParser.parse(buffer, Certificate);
	const canonical = new Uint8Array(AsnSerializer.serialize(parsed));
	if (
		canonical.length !== bytes.length ||
		!canonical.every((value, i) => bytes[i] === value)
	) {
		throw new Error("Expected a single DER certificate.");
	}
	const body = btoa(String.fromCharCode(...bytes))
		.match(/.{1,64}/g)
		?.join("\n");
	return `-----BEGIN CERTIFICATE-----\n${body}\n-----END CERTIFICATE-----\n`;
}

interface PemFileInputProps {
	id: "certificate" | "private_key";
	label: string;
	help: string;
	disabled?: boolean;
	configured?: boolean;
	onChange: (pem: string) => void;
	onIssue: (issue: string | null) => void;
	onRemove?: () => void;
}

export function PemFileInput({
	id,
	label,
	help,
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
			const message = "Choose a file smaller than 64 KB.";
			setError(message);
			onIssue(message);
			setReading(false);
			return;
		}
		setReading(true);
		onIssue("Wait for the file to finish loading.");
		const nextReader = new FileReader();
		reader.current = nextReader;
		nextReader.onload = () => {
			if (reader.current !== nextReader) return;
			const certificate = id === "certificate";
			let pem: string;
			try {
				pem = readPem(nextReader.result as ArrayBuffer, certificate);
			} catch {
				pem = "";
			}
			const pattern = certificate
				? /^-----BEGIN CERTIFICATE-----[\sA-Za-z0-9+/=]+-----END CERTIFICATE-----$/
				: /^-----BEGIN (RSA )?PRIVATE KEY-----[\sA-Za-z0-9+/=]+-----END \1PRIVATE KEY-----$/;
			if (!pattern.test(pem.trim()) || pem.length > 64 * 1024) {
				const message = certificate
					? "Choose a single public certificate in PEM or DER format."
					: "Choose an unencrypted RSA private key in PEM format.";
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
		nextReader.readAsArrayBuffer(file);
	};

	const populated = Boolean(configured || filename);
	const title = label.replace(" *", "");
	const Icon = populated && !dragging ? FileCheck2 : CloudUpload;

	return (
		<div className="min-w-0 space-y-2">
			<div className="flex h-7 items-center justify-between gap-2">
				<OAuthFieldLabel htmlFor={id} help={help}>
					{label}
				</OAuthFieldLabel>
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
				accept={
					id === "certificate" ? ".pem,.crt,.cer,.der" : ".pem,.key"
				}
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
									: id === "certificate"
										? "Drop a certificate here"
										: "Drop a PEM key here")}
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
