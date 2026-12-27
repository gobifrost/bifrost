import { FormEmbedCodePanel } from "./FormEmbedCodePanel";
import { HmacSecretCreateForm } from "./HmacSecretCreateForm";
import { HmacSecretDeleteDialog } from "./HmacSecretDeleteDialog";
import { HmacSecretReveal } from "./HmacSecretReveal";
import { HmacSecretList, type HmacSecretSummary } from "./HmacSecretList";
import { ShareDisclosure, ShareSection } from "./ShareSection";
/**
 * Form HMAC Integration Section
 *
 * HMAC sharing tab for trusted systems that sign dynamic embed parameters.
 */

import { useState, useEffect, useCallback, useRef } from "react";
import { Plus } from "lucide-react";
import { Button } from "@/components/ui/button";

import { authFetch } from "@/lib/api-client";
import { toast } from "sonner";
import { SignedFieldsControl } from "@/components/common/SignedFieldsControl";
import { ALL_FIELDS, embedIframeSnippet, signedFieldFromChoice } from "@/lib/embed-snippet";
import type { components } from "@/lib/v1";

// ============================================================================
// Types
// ============================================================================


type EmbedSecretCreated = components["schemas"]["EmbedSecretCreatedResponse"];

interface FormEmbedSectionProps {
	formId: string;
	onBusyChange?: ((busy: boolean) => void) | undefined;
}

// ============================================================================
// Component
// ============================================================================

export function FormEmbedSection({ formId, onBusyChange }: FormEmbedSectionProps) {
	const [secrets, setSecrets] = useState<HmacSecretSummary[]>([]);
	const [isLoading, setIsLoading] = useState(true);
	const [loadError, setLoadError] = useState(false);

	// Create form state
	const [isCreateOpen, setIsCreateOpen] = useState(false);
	const [createName, setCreateName] = useState("");
	const [createSecret, setCreateSecret] = useState("");
	const [createSignedFields, setCreateSignedFields] = useState(ALL_FIELDS);
	const [snippetSignedFields, setSnippetSignedFields] = useState(ALL_FIELDS);
	const [isCreating, setIsCreating] = useState(false);
	const [createError, setCreateError] = useState(false);

	// Reveal state (shown once after creation)
	const [revealedSecret, setRevealedSecret] =
		useState<EmbedSecretCreated | null>(null);

	// Delete confirmation state
	const [deleteTarget, setDeleteTarget] = useState<HmacSecretSummary | null>(null);
	const [isDeleting, setIsDeleting] = useState(false);
	const [isToggling, setIsToggling] = useState(false);
	const [exampleOpen, setExampleOpen] = useState(false);
	const [deleteError, setDeleteError] = useState(false);
	const mutationPending = useRef(false);
	const busy = isCreating || isDeleting || isToggling;
	useEffect(() => { onBusyChange?.(busy); }, [busy, onBusyChange]);
	useEffect(() => () => onBusyChange?.(false), [onBusyChange]);


	// ========================================================================
	// Data fetching
	// ========================================================================

	const fetchSecrets = useCallback(async () => {
		setIsLoading(true);
		try {
			const res = await authFetch(`/api/forms/${formId}/embed-secrets`);
			if (!res.ok) throw new Error("Could not load embed secrets");
			setSecrets(await res.json());
			setLoadError(false);
		} catch {
			setLoadError(true);
		} finally {
			setIsLoading(false);
		}
	}, [formId]);

	useEffect(() => {
		void (async () => {
			await fetchSecrets();
		})();
	}, [fetchSecrets]);

	// ========================================================================
	// Actions
	// ========================================================================

	const handleCreate = async (e: React.FormEvent) => {
		e.preventDefault();
		if (!createName.trim()) return;

		if (mutationPending.current) return;
		mutationPending.current = true;
		setIsCreating(true);
		setCreateError(false);
		try {
			const res = await authFetch(`/api/forms/${formId}/embed-secrets`, {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: JSON.stringify({
					name: createName.trim(),
					signed_field: signedFieldFromChoice(createSignedFields),
					...(createSecret.trim() && { secret: createSecret.trim() }),
				}),
			});
			if (!res.ok) throw new Error(await res.text());
			const created: EmbedSecretCreated = await res.json();
			setRevealedSecret(created);
			setIsCreateOpen(false);
			setCreateName("");
			setCreateSecret("");
			setCreateSignedFields(ALL_FIELDS);
			fetchSecrets();
			toast.success("Embed secret created");
		} catch {
			setCreateError(true);
		} finally {
			mutationPending.current = false;
			setIsCreating(false);
		}
	};

	const handleToggleActive = async (secret: HmacSecretSummary) => {
		if (mutationPending.current) return;
		mutationPending.current = true;
		setIsToggling(true);
		try {
			const res = await authFetch(
				`/api/forms/${formId}/embed-secrets/${secret.id}`,
				{
					method: "PATCH",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({ is_active: !secret.is_active }),
				},
			);
			if (!res.ok) throw new Error(await res.text());
			fetchSecrets();
			toast.success(
				secret.is_active ? "Secret deactivated" : "Secret activated",
			);
		} catch {
			toast.error("Failed to update secret");
		} finally { mutationPending.current = false; setIsToggling(false); }
	};

	const handleDelete = async () => {
		if (!deleteTarget || mutationPending.current) return;
		mutationPending.current = true;
		setIsDeleting(true);
		setDeleteError(false);
		try {
			const res = await authFetch(
				`/api/forms/${formId}/embed-secrets/${deleteTarget.id}`,
				{ method: "DELETE" },
			);
			if (!res.ok) throw new Error(await res.text());
			setSecrets(current => current.filter(secret => secret.id !== deleteTarget.id));
			setDeleteTarget(null);
			fetchSecrets();
			toast.success("Secret deleted");
		} catch {
			setDeleteError(true);
		} finally { mutationPending.current = false; setIsDeleting(false); }
	};

	// ========================================================================
	// Code snippets
	// ========================================================================

	const embedUrl = `${window.location.origin}/embed/forms/${formId}`;

	const iframeSnippet = embedIframeSnippet(embedUrl, snippetSignedFields);
	// ========================================================================
	// Render
	// ========================================================================

	return (
		<>
			<div className="space-y-6">
				<ShareSection
					title="Embed Secrets"
					description="Trusted systems sign iframe URLs with these secrets. After submission, the iframe opens the execution result for that signed session."
					action={
						<Button type="button" className="min-h-11" disabled={busy} onClick={() => { setCreateError(false); setIsCreateOpen(true); }}>
							<Plus aria-hidden="true" className="size-4" />
							Create Secret
						</Button>
					}
				>
					<HmacSecretList secrets={secrets} loading={isLoading} busy={busy} error={loadError} onRetry={() => void fetchSecrets()} onToggle={secret => void handleToggleActive(secret)} onDelete={secret => { setDeleteError(false); setDeleteTarget(secret); }} />

					{isCreateOpen && (
						<HmacSecretCreateForm name={createName} secret={createSecret} signedFields={createSignedFields} busy={busy} creating={isCreating} error={createError} onName={setCreateName} onSecret={setCreateSecret} onSignedFields={setCreateSignedFields} onSubmit={handleCreate} onCancel={() => {
							setIsCreateOpen(false);
							setCreateName("");
							setCreateSecret("");
							setCreateSignedFields(ALL_FIELDS);
							setCreateError(false);
						}} />
					)}

					{revealedSecret && (
						<HmacSecretReveal key={revealedSecret.id} value={revealedSecret.raw_secret} onDismiss={() => setRevealedSecret(null)} />
					)}
				</ShareSection>

				<ShareDisclosure title="Example Embed Code" description="An iframe snippet showing how to sign the embed URL." open={exampleOpen} onOpenChange={setExampleOpen}>
					<SignedFieldsControl legend="Example Signed Fields" value={snippetSignedFields} onChange={setSnippetSignedFields} />
					<FormEmbedCodePanel code={iframeSnippet} />
				</ShareDisclosure>
			</div>

			{/* ============ Delete Confirmation ============ */}
			<HmacSecretDeleteDialog name={deleteTarget?.name ?? null} pending={isDeleting} error={deleteError} onClose={() => { if (!mutationPending.current) setDeleteTarget(null); }} onConfirm={() => void handleDelete()} />
		</>
	);
}
