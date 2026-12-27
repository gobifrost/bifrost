/** Signed-field choices and matching snippets for iframe embed integrations. */

export interface SignedFieldsChoice {
	mode: "all" | "one";
	field: string;
}

export const ALL_FIELDS: SignedFieldsChoice = { mode: "all", field: "" };

/** The API value: null signs all fields, otherwise the one signed field name. */
export function signedFieldFromChoice(choice: SignedFieldsChoice): string | null {
	return choice.mode === "all" ? null : choice.field.trim();
}

/** A user-facing problem with the choice, or null when it can be saved. */
export function signedFieldError(choice: SignedFieldsChoice): string | null {
	if (choice.mode === "all") return null;
	const field = choice.field.trim();
	if (!field) return "Enter the field to sign.";
	if (field === "hmac") return "The hmac field carries the signature and cannot be signed.";
	if (field.length > 255) return "Use a field name of 255 characters or fewer.";
	return null;
}

export function signedFieldsLabel(signedField: string | null): string {
	return signedField ?? "All Fields";
}

export function embedIframeSnippet(embedUrl: string, choice: SignedFieldsChoice): string {
	const iframe = (query: string) => `<iframe
  src="${embedUrl}?${query}"
  style="width: 100%; height: 600px; border: none;"
  allow="clipboard-write"
></iframe>
`;
	if (choice.mode === "one") {
		const field = encodeURIComponent(choice.field.trim() || "FIELD_NAME");
		return `<!-- One Field: sign only the raw value of ${field} with HMAC-SHA256 (base64).
     URL-encode the signature in the link. Other link values are not verified. -->
${iframe(`${field}=VALUE&hmac=COMPUTED_HMAC`)}`;
	}
	return `<!-- All Fields: sign every query parameter except hmac with HMAC-SHA256 (hex).
     Sort parameters by key and join them as key=value pairs with "&".
     Before joining, write "%" as "%25" and "&" as "%26" in keys and values,
     and "=" as "%3D" in keys. -->
${iframe("param1=value1&hmac=COMPUTED_HMAC")}`;
}
