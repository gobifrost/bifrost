import { useState } from "react";
import { AsnParser } from "@peculiar/asn1-schema";
import { Certificate } from "@peculiar/asn1-x509";
import { AlertTriangle } from "lucide-react";

function readExpiry(pem: string) {
	const encoded = pem.replace(
		/-----BEGIN CERTIFICATE-----|-----END CERTIFICATE-----|\s/g,
		"",
	);
	const der = Uint8Array.from(atob(encoded), (char) => char.charCodeAt(0));
	return AsnParser.parse(
		der,
		Certificate,
	).tbsCertificate.validity.notAfter.getTime();
}

export function CertificateExpiry(
	props: ({ pem: string } | { expiresAt: string }) & { automatic?: boolean },
) {
	const [now] = useState(Date.now);
	let expiry: Date;
	try {
		expiry =
			"pem" in props ? readExpiry(props.pem) : new Date(props.expiresAt);
	} catch {
		return (
			<p role="alert" className="text-sm text-destructive">
				Could not read the certificate. Choose a PEM certificate.
			</p>
		);
	}
	const remaining = expiry.getTime() - now;
	const expired = remaining <= 0;
	const soon = remaining <= 30 * 86400000;
	const daysLeft = Math.ceil(remaining / 86400000);
	const date = expiry.toLocaleDateString(undefined, { dateStyle: "medium" });
	return (
		<p
			role={soon ? "alert" : undefined}
			className={
				soon
					? "flex items-start gap-2 rounded-md bg-warning/10 p-2 text-sm font-medium text-foreground"
					: "text-sm text-muted-foreground"
			}
		>
			{soon && <AlertTriangle className="mt-0.5 size-4 shrink-0" />}
			<span>
				Certificate {expired ? "expired" : "expires"} {date}.
				{expired && " Replace it now."}
				{soon &&
					!expired &&
					!props.automatic &&
					(daysLeft === 1
						? " Less than a day left to replace it."
						: ` ${daysLeft} days left to replace it.`)}
			</span>
		</p>
	);
}
