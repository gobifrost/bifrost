export function isObjectIdRequired(error: unknown) {
	if (!error || typeof error !== "object" || !("detail" in error))
		return false;
	const detail = error.detail;
	return (
		!!detail &&
		typeof detail === "object" &&
		"code" in detail &&
		detail.code === "entra_object_id_required"
	);
}
