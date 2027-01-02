import { useState, type Dispatch, type SetStateAction } from "react";
import {
	ChevronDown,
	Download,
	FileKey2,
	Loader2,
	RefreshCw,
} from "lucide-react";
import { AsnParser, AsnSerializer } from "@peculiar/asn1-schema";
import { Certificate } from "@peculiar/asn1-x509";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
	Select,
	SelectContent,
	SelectItem,
	SelectTrigger,
	SelectValue,
} from "@/components/ui/select";
import { OAuthFieldHelp, OAuthFieldLabel } from "./OAuthFieldLabel";
import { CertificateExpiry } from "./CertificateExpiry";
import { PemFileInput } from "./PemFileInput";
import type { OAuthProviderData } from "./OAuthProviderEditor";

interface OAuthCertificateFieldsProps {
	data: OAuthProviderData;
	setData: Dispatch<SetStateAction<OAuthProviderData>>;
	savedCertificate: string;
	isEntra: boolean;
	canGenerate: boolean;
	generating: boolean;
	disabled: boolean;
	onGenerate: () => void;
	setFileIssues: Dispatch<SetStateAction<Record<string, string | null>>>;
	setSubmitError: (error: string | null) => void;
}

export function OAuthCertificateFields({
	data,
	setData,
	savedCertificate,
	isEntra,
	canGenerate,
	generating,
	disabled,
	onGenerate,
	setFileIssues,
	setSubmitError,
}: OAuthCertificateFieldsProps) {
	const [upload, setUpload] = useState(!canGenerate);
	const draft = Boolean(data.certificate_draft_id);
	const saved = data.has_private_key;
	const busy = disabled || generating;
	const reset = (useUpload: boolean) => {
		setUpload(useUpload);
		setFileIssues({});
		setSubmitError(null);
		setData((current) => ({
			...current,
			private_key: "",
			certificate_draft_id: null,
			certificate: savedCertificate,
		}));
	};
	const onFile = (name: "private_key" | "certificate", value: string) => {
		setSubmitError(null);
		setData((current) => ({ ...current, [name]: value }));
	};
	const onIssue = (
		name: "private_key" | "certificate",
		value: string | null,
	) => {
		setFileIssues((current) => ({ ...current, [name]: value }));
	};
	const downloadPublicKey = async (format: "pem" | "jwks") => {
		try {
			const der = Uint8Array.from(
				atob(data.certificate.replace(/-----[^-]+-----|\s/g, "")),
				(c) => c.charCodeAt(0),
			);
			const spki = AsnSerializer.serialize(
				AsnParser.parse(der, Certificate).tbsCertificate
					.subjectPublicKeyInfo,
			);
			const link = document.createElement("a");
			if (format === "pem") {
				const body = btoa(String.fromCharCode(...new Uint8Array(spki)))
					.match(/.{1,64}/g)
					?.join("\n");
				link.href =
					"data:application/x-pem-file," +
					encodeURIComponent(
						"-----BEGIN PUBLIC KEY-----\n" +
							body +
							"\n-----END PUBLIC KEY-----\n",
					);
				link.download = "bifrost-public.pem";
			} else {
				const key = await crypto.subtle.importKey(
					"spki",
					spki,
					{ name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
					true,
					["verify"],
				);
				const { kty, n, e } = await crypto.subtle.exportKey("jwk", key);
				const jwks = {
					keys: [
						{
							kty,
							n,
							e,
							use: "sig",
							alg: data.signing_algorithm,
							kid: data.key_id || undefined,
						},
					],
				};
				link.href =
					"data:application/json," +
					encodeURIComponent(JSON.stringify(jwks, null, 2));
				link.download = "bifrost-jwks.json";
			}
			link.click();
		} catch {
			setSubmitError(
				"Could not export the public key. Check the certificate and use a secure browser connection.",
			);
		}
	};

	return (
		<>
			<section
				aria-label="Signing certificate"
				className="space-y-3 rounded-lg border border-border/70 bg-muted/15 p-4"
			>
				<div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
					<div className="flex items-center gap-2">
						<FileKey2
							className="size-4 text-muted-foreground"
							aria-hidden="true"
						/>
						<OAuthFieldLabel help="Bifrost encrypts the private key and uses it to sign token requests. Your provider only needs the public certificate or key. Workflows receive only access tokens.">
							Certificate
						</OAuthFieldLabel>
					</div>
					{isEntra && (
						<span className="flex items-center gap-1 text-xs text-muted-foreground">
							<RefreshCw
								className="size-3.5 text-primary"
								aria-hidden="true"
							/>
							Renews automatically 30 days before expiry
							<OAuthFieldHelp
								field="Automatic Renewal"
								help="Bifrost uses your app’s current certificate to register and verify a replacement with Microsoft Graph. Rotating the app’s own certificate needs no additional Graph permissions."
							/>
						</span>
					)}
					{!isEntra && data.certificate && (
						<span className="text-xs text-muted-foreground">
							Manual Certificate Renewal
						</span>
					)}
				</div>
				{upload ? (
					<>
						<div className="grid gap-4 sm:grid-cols-2">
							<PemFileInput
								id="private_key"
								label="Private Key *"
								disabled={busy}
								configured={saved}
								help="Choose an unencrypted RSA private key in PEM format, at least 2048 bits. Leave a saved key in place to keep using it."
								onChange={(pem) => onFile("private_key", pem)}
								onIssue={(issue) =>
									onIssue("private_key", issue)
								}
							/>
							<PemFileInput
								id="certificate"
								label={
									isEntra
										? "Public Certificate *"
										: "Public Certificate"
								}
								help={
									isEntra
										? "Use the matching public certificate registered on your Entra app. Both PEM and DER files are accepted."
										: "Optional. Use a matching PEM or DER certificate to include its SHA-256 thumbprint and track expiry. If your provider requires a key ID, enter it under Advanced."
								}
								disabled={busy}
								configured={Boolean(data.certificate)}
								onRemove={() => onFile("certificate", "")}
								onChange={(pem) => onFile("certificate", pem)}
								onIssue={(issue) =>
									onIssue("certificate", issue)
								}
							/>
						</div>
						<div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
							<p className="text-xs text-muted-foreground">
								PEM key and PEM or DER certificate. Up to 64 KB
								each.
							</p>
							{canGenerate && (
								<Button
									type="button"
									variant="link"
									size="sm"
									disabled={busy}
									onClick={() => reset(false)}
								>
									{saved
										? "Keep Saved Key"
										: "Generate Instead"}
								</Button>
							)}
						</div>
					</>
				) : (
					<>
						{!saved && !draft && (
							<p className="text-sm leading-5 text-muted-foreground">
								{isEntra
									? "Generate a certificate here, then upload the public file to your Entra app."
									: "Generate a key pair here, then register the public certificate or key with your provider."}{" "}
								Bifrost keeps the private key encrypted.
							</p>
						)}
						{draft && (
							<p role="status" className="text-sm leading-6">
								{isEntra ? (
									<>
										Upload the .cer file in your Entra app
										under{" "}
										<strong className="font-medium">
											Certificates &amp; secrets →
											Certificates
										</strong>
										. Verify and save within 30 minutes.
									</>
								) : (
									<>
										Register the certificate and save within
										30 minutes. For a public key or JWKS,
										open Advanced.
									</>
								)}
							</p>
						)}
						{saved && !draft && !data.certificate && (
							<p className="text-sm text-muted-foreground">
								Your private key is saved. Register a
								replacement with your provider before saving it
								here.
							</p>
						)}
					</>
				)}
				{data.certificate && (
					<CertificateExpiry
						pem={data.certificate}
						automatic={isEntra}
					/>
				)}
				{!upload && (
					<div className="flex flex-wrap items-center gap-2 [&>button]:max-sm:w-full [&>a]:max-sm:w-full">
						{data.certificate && (
							<Button type="button" variant="outline" asChild>
								<a
									download={
										isEntra ? "bifrost.cer" : "bifrost.pem"
									}
									href={
										isEntra
											? "data:application/pkix-cert;base64," +
												data.certificate.replace(
													/-----[^-]+-----|\s/g,
													"",
												)
											: "data:application/x-pem-file," +
												encodeURIComponent(
													data.certificate,
												)
									}
								>
									<Download aria-hidden="true" /> Download
									Certificate
								</a>
							</Button>
						)}
						{draft ? (
							<Button
								type="button"
								variant="ghost"
								disabled={busy}
								onClick={() => reset(false)}
							>
								{saved ? "Cancel Replacement" : "Discard Draft"}
							</Button>
						) : (
							<>
								<Button
									type="button"
									variant="outline"
									disabled={busy}
									onClick={onGenerate}
								>
									{generating && (
										<Loader2
											aria-hidden="true"
											className="animate-spin motion-reduce:animate-none"
										/>
									)}
									{generating
										? "Generating…"
										: saved
											? "Generate Replacement"
											: "Generate Certificate"}
								</Button>
								<Button
									type="button"
									variant="link"
									disabled={busy}
									onClick={() => reset(true)}
								>
									Use Existing Certificate
								</Button>
							</>
						)}
					</div>
				)}
			</section>
			<details className="group/advanced space-y-4">
				<summary className="flex w-fit cursor-pointer list-none items-center gap-1.5 rounded-sm py-1 text-sm font-medium text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
					<ChevronDown
						aria-hidden="true"
						className="size-4 transition-transform group-open/advanced:rotate-180 motion-reduce:transition-none"
					/>
					Advanced
				</summary>
				{isEntra ? (
					<div className="space-y-2">
						<OAuthFieldLabel
							htmlFor="entra-scope"
							help="Use the API’s resource identifier followed by /.default. This requests the application permissions already granted for that API."
						>
							Scope
						</OAuthFieldLabel>
						<Input
							required
							id="entra-scope"
							value={data.scopes}
							disabled={disabled}
							onChange={(e) =>
								setData({
									...data,
									scopes: e.target.value,
								})
							}
						/>
						<p className="text-xs text-muted-foreground">
							Bifrost uses PS256, the certificate’s SHA-256
							thumbprint and the tenant token URL. No key ID is
							required.
						</p>
					</div>
				) : (
					<>
						{data.certificate && (
							<div className="flex gap-2 flex-wrap">
								<Button
									variant="outline"
									type="button"
									onClick={() => downloadPublicKey("pem")}
								>
									<Download aria-hidden="true" /> Download
									Public Key
								</Button>
								<Button
									variant="outline"
									type="button"
									onClick={() => downloadPublicKey("jwks")}
								>
									<Download aria-hidden="true" /> Download
									JWKS
								</Button>
							</div>
						)}
						<div className="grid gap-4 md:grid-cols-2">
							<div className="space-y-2">
								<OAuthFieldLabel
									htmlFor="signing_algorithm"
									help="Use the algorithm your provider accepts for client assertions. Both RS256 and PS256 use an RSA private key."
								>
									Signing Algorithm
								</OAuthFieldLabel>
								<Select
									value={data.signing_algorithm}
									disabled={disabled}
									onValueChange={(
										value: OAuthProviderData["signing_algorithm"],
									) =>
										setData({
											...data,
											signing_algorithm: value,
										})
									}
								>
									<SelectTrigger
										id="signing_algorithm"
										className="h-11 w-full"
									>
										<SelectValue />
									</SelectTrigger>
									<SelectContent>
										<SelectItem value="RS256">
											RS256
										</SelectItem>
										<SelectItem value="PS256">
											PS256
										</SelectItem>
									</SelectContent>
								</Select>
							</div>
							<div className="space-y-2">
								<OAuthFieldLabel
									htmlFor="key_id"
									help="Optional. Enter the key ID from your provider if it requires a kid header. Bifrost calculates the SHA-256 thumbprint from the certificate separately."
								>
									Key ID
								</OAuthFieldLabel>
								<Input
									id="key_id"
									value={data.key_id}
									disabled={disabled}
									onChange={(event) =>
										setData({
											...data,
											key_id: event.target.value,
										})
									}
									placeholder="Optional provider key ID"
								/>
							</div>
						</div>
						<div className="space-y-2">
							<OAuthFieldLabel
								htmlFor="assertion_audience"
								help="The recipient of the signed client assertion. Leave blank to use the token URL unless your provider specifies a different audience."
							>
								Assertion Audience
							</OAuthFieldLabel>
							<Input
								id="assertion_audience"
								value={data.assertion_audience}
								disabled={disabled}
								onChange={(event) =>
									setData({
										...data,
										assertion_audience: event.target.value,
									})
								}
								placeholder="Defaults to the token URL"
							/>
						</div>
					</>
				)}
			</details>
		</>
	);
}
