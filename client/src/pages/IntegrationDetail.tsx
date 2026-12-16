import { IntegrationWorkflowLinks } from "@/components/integrations/IntegrationWorkflowLinks";
import { IntegrationReadError } from "@/components/integrations/IntegrationReadError";
import { failedMappings } from "@/components/integrations/mapping-save";
import { IntegrationPageHeader } from "@/components/integrations/IntegrationPageHeader";
import { useState, useEffect, useMemo, useRef } from "react";
import { useParams, Link, useNavigate, useSearchParams } from "react-router-dom";
import { XCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
	PageScrollArea,
	PageWorkspace,
} from "@/components/layout/PageWorkspace";
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
	CardTitle,
} from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { IntegrationDeleteDialog } from "@/components/integrations/IntegrationDeleteDialog";
import { toast } from "sonner";
import {
	useIntegration,
	useUpdateMapping,
	useDeleteMapping,
	useUpdateIntegrationConfig,
	useTestIntegration,
	useBatchUpsertMappings,
	useCreateMapping,
	useAuthorizeMapping,
	useDisconnectMapping,
	useRefreshMapping,
	useUpdateIntegration,
	useIntegrationInstances,
	useCreateIntegrationInstance,
	useUpdateIntegrationInstance,
	useDeleteIntegrationInstance,
	planOrgConfigSave,
	type IntegrationTestResponse,
} from "@/services/integrations";
import { $api } from "@/lib/api-client";
import { useQueryClient } from "@tanstack/react-query";
import {
	useAuthorizeOAuthConnection,
	useRefreshOAuthToken,
	useDeleteOAuthConnection,
} from "@/hooks/useOAuth";
import { isExpired, expiresSoon } from "@/lib/client-types";
import { CreateOAuthConnectionDialog } from "@/components/oauth/CreateOAuthConnectionDialog";
import { CreateIntegrationDialog } from "@/components/integrations/CreateIntegrationDialog";
import { OrgConfigDialog } from "@/components/integrations/OrgConfigDialog";
import { ConfigOverridesTab } from "@/components/integrations/ConfigOverridesTab";
import { useIntegrationEntities } from "@/hooks/useIntegrationEntities";
import { useAutoMatch } from "@/hooks/useAutoMatch";
import { GenerateSDKDialog } from "@/components/integrations/GenerateSDKDialog";
import {
	IntegrationOAuthAlert,
	IntegrationStatusChips,
	type IntegrationOverviewProps,
} from "@/components/integrations/IntegrationOverview";
import {
	IntegrationMappingsTab,
	type OrgWithMapping,
	type PendingMappingAction,
} from "@/components/integrations/IntegrationMappingsTab";
import { IntegrationTestPanel } from "@/components/integrations/IntegrationTestPanel";
import { IntegrationDefaultsDialog } from "@/components/integrations/IntegrationDefaultsDialog";
import {
	IntegrationSetupNotesContext,
	IntegrationSetupNotesDialog,
} from "@/components/integrations/IntegrationSetupNotes";
import { GLOBAL_TARGET, orgTarget } from "@/lib/authorization";
import { useAuthorization } from "@/services/authorization";
import { exportEntities } from "@/services/exportImport";
import {
	IntegrationInstanceSelector,
	type IntegrationInstanceOption,
} from "@/components/integrations/IntegrationInstanceSelector";
import {
	AddIntegrationInstanceDialog,
	ManageIntegrationInstancesDialog,
} from "@/components/integrations/IntegrationInstanceDialogs";

interface MappingFormData {
	organization_id: string;
	entity_id: string;
	entity_name: string;
	oauth_token_id?: string;
	config: Record<string, unknown>;
}

export function IntegrationDetail() {
	const { id: routeIntegrationId } = useParams<{ id: string }>();
	const navigate = useNavigate();
	const [searchParams, setSearchParams] = useSearchParams();
	const authorization = useAuthorization();
	const canManageDefinitions = authorization.canAt(
		"integrations.readwrite",
		GLOBAL_TARGET,
	);
	const canManageMapping = (organizationId: string) =>
		authorization.canAt(
			"integrations.readwrite",
			orgTarget(organizationId),
		);
	const canExport = authorization.canAt("integrations.read", GLOBAL_TARGET);

	const [oauthConfigDialogOpen, setOAuthConfigDialogOpen] = useState(false);
	const [editDialogOpen, setEditDialogOpen] = useState(false);
	const [notesDialogOpen, setNotesDialogOpen] = useState(false);
	const [showSetupNotes, setShowSetupNotes] = useState(true);
	const [isExporting, setIsExporting] = useState(false);
	const [configDialogOpen, setConfigDialogOpen] = useState(false);
	const [defaultsDialogOpen, setDefaultsDialogOpen] = useState(false);
	const [defaultsError, setDefaultsError] = useState<string | null>(null);
	const [defaultsFormValues, setDefaultsFormValues] = useState<
		Record<string, unknown>
	>({});
	const [selectedOrgForConfig, setSelectedOrgForConfig] = useState<
		OrgWithMapping | undefined
	>();
	const [deleteMappingConfirm, setDeleteMappingConfirm] =
		useState<OrgWithMapping | null>(null);
	const [editingOAuthConfig, setEditingOAuthConfig] = useState(false);
	const [deleteOAuthDialogOpen, setDeleteOAuthDialogOpen] = useState(false);
	const [generateSDKDialogOpen, setGenerateSDKDialogOpen] = useState(false);
	const [testDialogOpen, setTestDialogOpen] = useState(false);
	const [testOrgId, setTestOrgId] = useState<string | null>(null);
	const [testEndpoint, setTestEndpoint] = useState<string>("/");
	const [testResult, setTestResult] =
		useState<IntegrationTestResponse | null>(null);
	const [addInstanceOpen, setAddInstanceOpen] = useState(false);
	const [manageInstancesOpen, setManageInstancesOpen] = useState(false);
	const [instanceSettingsOpen, setInstanceSettingsOpen] = useState(false);

	const queryClient = useQueryClient();
	const updateIntegrationMutation = useUpdateIntegration();

	// Resolve a direct legacy child URL before loading its definition's instance list.
	const {
		data: routedIntegration,
	} = useIntegration(routeIntegrationId || "");
	const definitionId = routedIntegration?.definition_id ?? routeIntegrationId ?? "";
	const requestedInstanceId = searchParams.get("instance");
	const selectedInstanceId =
		requestedInstanceId ?? routedIntegration?.id ?? definitionId;
	const integrationId = selectedInstanceId;
	const {
		data: integration,
		isLoading: isLoadingIntegration,
		isError: isIntegrationError,
		isFetching: isFetchingIntegration,
		refetch: refetchIntegration,
	} = useIntegration(selectedInstanceId);
	const {
		data: instancesData,
		isLoading: isLoadingInstances,
	} = useIntegrationInstances(definitionId);
	const instances = (instancesData?.instances ?? []) as IntegrationInstanceOption[];
	const createInstanceMutation = useCreateIntegrationInstance();
	const updateInstanceMutation = useUpdateIntegrationInstance();
	const deleteInstanceMutation = useDeleteIntegrationInstance();

	useEffect(() => {
		if (
			routeIntegrationId &&
			routedIntegration &&
			routedIntegration.definition_id !== routeIntegrationId
		) {
			const next = new URLSearchParams(searchParams);
			next.set("instance", routedIntegration.id);
			navigate(`/integrations/${routedIntegration.definition_id}?${next.toString()}`, {
				replace: true,
			});
		}
	}, [navigate, routeIntegrationId, routedIntegration, searchParams]);

	// Fetch organizations
	const {
		data: orgsData,
		isLoading: isLoadingOrgs,
		isError: isOrgsError,
		isFetching: isFetchingOrgs,
		refetch: refetchOrgs,
	} = $api.useQuery("get", "/api/organizations");

	const updateMutation = useUpdateMapping();
	const deleteMutation = useDeleteMapping();
	const updateConfigMutation = useUpdateIntegrationConfig();
	const authorizeMutation = useAuthorizeOAuthConnection();
	const refreshMutation = useRefreshOAuthToken();
	const deleteOAuthMutation = useDeleteOAuthConnection();
	const testMutation = useTestIntegration();
	const batchMutation = useBatchUpsertMappings();
	const createMappingMutation = useCreateMapping();
	const authorizeMappingMutation = useAuthorizeMapping();
	const disconnectMappingMutation = useDisconnectMapping();
	const refreshMappingMutation = useRefreshMapping();
	const isSavingInstanceData =
		updateMutation.isPending ||
		deleteMutation.isPending ||
		updateConfigMutation.isPending ||
		batchMutation.isPending ||
		createMappingMutation.isPending ||
		authorizeMappingMutation.isPending ||
		disconnectMappingMutation.isPending ||
		refreshMappingMutation.isPending ||
		testMutation.isPending;
	const [pendingMappingAction, setPendingMappingActionState] =
		useState<PendingMappingAction | null>(null);
	const pendingMappingActionRef = useRef<PendingMappingAction | null>(null);

	const setPendingMappingAction = (next: PendingMappingAction | null) => {
		pendingMappingActionRef.current = next;
		setPendingMappingActionState(next);
	};

	const clearPendingMappingAction = (expected: PendingMappingAction) => {
		const current = pendingMappingActionRef.current;
		if (
			current?.orgId === expected.orgId &&
			current.action === expected.action
		) {
			setPendingMappingAction(null);
		}
	};

	// Memoize to stabilize references for the useEffect that combines them
	const organizations = useMemo(
		() => (Array.isArray(orgsData) ? orgsData : []),
		[orgsData],
	);
	const homeOrganization = useMemo(() => {
		const id = authorization.authorization?.home_organization_id;
		const name = authorization.authorization?.home_organization_name;
		return id && name ? { id, name } : undefined;
	}, [authorization.authorization]);
	const canTestAt = (organizationId: string | null) =>
		authorization.canAt("integrations.read", orgTarget(organizationId));
	const testableOrganizations = (() => {
		const known = new Map(
			organizations.map((organization: { id: string; name: string }) => [
				organization.id,
				organization,
			]),
		);
		if (homeOrganization) known.set(homeOrganization.id, homeOrganization);
		return [...known.values()].filter((organization) =>
			authorization.canAt(
				"integrations.read",
				orgTarget(organization.id),
			),
		);
	})();
	const mappings = useMemo(
		() => integration?.mappings || [],
		[integration?.mappings],
	);

	// Fetch entities from data provider
	const {
		data: entities = [],
		isLoading: isLoadingEntities,
		isError: isEntitiesError,
		isFetching: isFetchingEntities,
		refetch: refetchEntities,
	} = useIntegrationEntities(integration?.list_entities_data_provider_id);

	// Auto-match hook
	const {
		suggestions: autoMatchSuggestions,
		matchStats,
		isMatching,
		runAutoMatch,
		acceptSuggestion,
		rejectSuggestion,
		acceptAll,
		clearSuggestions,
	} = useAutoMatch({
		organizations: organizations.map(
			(org: { id: string; name: string }) => ({
				id: org.id,
				name: org.name,
			}),
		),
		entities: entities.map((e) => ({ value: e.value, label: e.label })),
		existingMappings: mappings
			.filter((m) => m.organization_id != null)
			.map((m) => ({
				organization_id: m.organization_id!,
				entity_id: m.entity_id,
			})),
	});

	// OAuth config from integration (now returned directly from GET /api/integrations/{id})
	const oauthConfig = integration?.oauth_config;

	// OAuth status helpers using the oauth_config from integration
	const isWorkloadIdentity =
		oauthConfig?.oauth_flow_type === "workload_identity";
	const isOAuthConnected =
		!isWorkloadIdentity && oauthConfig?.status === "completed";
	const isOAuthExpired =
		!isWorkloadIdentity &&
		oauthConfig?.expires_at &&
		isExpired(oauthConfig.expires_at);
	const isOAuthExpiringSoon =
		!isWorkloadIdentity &&
		oauthConfig?.expires_at &&
		!isOAuthExpired &&
		expiresSoon(oauthConfig.expires_at, 15); // 15 minutes matches the refresh scheduler interval
	const canUseAuthCodeFlow =
		!!oauthConfig &&
		oauthConfig.oauth_flow_type !== "client_credentials" &&
		!isWorkloadIdentity;
	const isBifrostClientIdentity =
		oauthConfig?.client_id ===
		`${window.location.origin}/api/integrations/${integrationId}/personal/oauth/client-metadata.json`;

	// Combine organizations with their mappings using useMemo
	const orgsWithMappings = useMemo((): OrgWithMapping[] => {
		if (isLoadingOrgs || isLoadingIntegration) {
			return [];
		}
		const mappingByOrg = new Map(
			mappings.map((mapping) => [mapping.organization_id, mapping]),
		);
		return organizations.map((org) => {
			const existingMapping = mappingByOrg.get(org.id);

			const formData: MappingFormData = existingMapping
				? {
						organization_id:
							existingMapping.organization_id ?? org.id,
						entity_id: existingMapping.entity_id,
						entity_name: existingMapping.entity_name || "",
						oauth_token_id:
							existingMapping.oauth_token_id || undefined,
						config: existingMapping.config || {},
					}
				: {
						organization_id: org.id,
						entity_id: "",
						entity_name: "",
						config: {},
					};

			return {
				id: org.id,
				name: org.name,
				tags: org.tags,
				mapping: existingMapping,
				formData,
			};
		});
	}, [organizations, mappings, isLoadingOrgs, isLoadingIntegration]);
	const canManageAllMappings =
		orgsWithMappings.length > 0 &&
		orgsWithMappings.every((organization) =>
			canManageMapping(organization.id),
		);
	const selectInstance = (instanceId: string) => {
		const next = new URLSearchParams(searchParams);
		if (instanceId === definitionId) next.delete("instance");
		else next.set("instance", instanceId);
		setSearchParams(next);
	};

	const createInstance = async (input: {
		name: string;
		key: string;
		authentication_method: "config" | "oauth";
	}) => {
		const created = await createInstanceMutation.mutateAsync({
			params: { path: { definition_id: definitionId } },
			body: input,
		});
		toast.success(`${created.name} instance added`);
		selectInstance(created.id);
	};

	const renameInstance = async (instanceId: string, name: string) => {
		await updateInstanceMutation.mutateAsync({
			params: { path: { definition_id: definitionId, instance_id: instanceId } },
			body: { name },
		});
		toast.success("Instance renamed");
	};

	const deleteInstance = async (instanceId: string) => {
		await deleteInstanceMutation.mutateAsync({
			params: { path: { definition_id: definitionId, instance_id: instanceId } },
		});
		if (instanceId === selectedInstanceId) selectInstance(definitionId);
		toast.success("Instance deleted");
	};

	// Listen for OAuth success messages from popup window
	useEffect(() => {
		const handleMessage = (event: MessageEvent) => {
			// Verify origin for security
			if (event.origin !== window.location.origin) {
				return;
			}

			// Check if this is an OAuth success message
			if (event.data?.type === "oauth_success") {
				// Refresh integration (includes OAuth config)
				refetchIntegration();
				// Also refresh per-mapping data (entity_id, oauth_token_id) so
				// the table row updates without a manual page refresh.
				if (integrationId) {
					queryClient.invalidateQueries({
						queryKey: [
							"get",
							"/api/integrations/{integration_id}/mappings",
							{
								params: {
									path: { integration_id: integrationId },
								},
							},
						],
					});
				}
				toast.success("OAuth connection established successfully");
			}
		};

		window.addEventListener("message", handleMessage);

		// Cleanup listener on unmount
		return () => {
			window.removeEventListener("message", handleMessage);
		};
	}, [refetchIntegration, queryClient, integrationId]);

	const [mappingSaveError, setMappingSaveError] = useState<string | null>(
		null,
	);
	const [failedMappingBatch, setFailedMappingBatch] = useState<Array<{
		organization_id: string;
		entity_id: string;
		entity_name?: string;
	}> | null>(null);
	const mappingSaveActive = useRef(false);
	const saveMappings = async (
		mappingsToSave: Array<{
			organization_id: string;
			entity_id: string;
			entity_name?: string;
		}>,
	) => {
		if (
			!mappingsToSave.every((mapping) =>
				canManageMapping(mapping.organization_id),
			)
		)
			return;
		if (mappingSaveActive.current) return;
		mappingSaveActive.current = true;
		setMappingSaveError(null);
		setFailedMappingBatch(null);
		try {
			const result = await batchMutation.mutateAsync({
				params: { path: { integration_id: integrationId! } },
				body: { mappings: mappingsToSave },
			});
			const total = result.created + result.updated;
			if (result.errors?.length) {
				setMappingSaveError(
					`Saved ${total} mapping(s), but ${result.errors.length} failed. Review your mappings and retry the failed items.`,
				);
				setFailedMappingBatch(
					failedMappings(mappingsToSave, result.errors),
				);
			} else {
				toast.success(`Saved ${total} mapping(s)`);
			}
		} catch {
			setMappingSaveError(
				"Unable to save mappings. Your attempted values are available to retry.",
			);
			setFailedMappingBatch(mappingsToSave);
		} finally {
			mappingSaveActive.current = false;
		}
	};

	const handleEntitySelect = async (
		orgId: string,
		entityId: string,
		entityName?: string,
	) => {
		try {
			await saveMappings([
				{
					organization_id: orgId,
					entity_id: entityId,
					entity_name: entityName,
				},
			]);
		} catch {
			toast.error("Failed to save mapping");
		}
	};

	const handleDeleteMappingClick = (org: OrgWithMapping) => {
		if (!canManageMapping(org.id)) return;
		setDeleteMappingConfirm(org);
	};

	const handleConnectMapping = async (org: OrgWithMapping) => {
		if (!integrationId || !canManageMapping(org.id)) return;
		if (pendingMappingActionRef.current) return;
		const pendingAction: PendingMappingAction = {
			orgId: org.id,
			action: "connect",
		};
		setPendingMappingAction(pendingAction);
		// Use the same redirect_uri shape as the integration-level Connect so the
		// shared OAuthCallback page (route /oauth/callback/:integrationId) handles
		// both flows. The state token carries mapping_id for the per-mapping path.
		const redirectUri = `${window.location.origin}/oauth/callback/${integrationId}`;

		try {
			// If there's no mapping row yet, create an empty one so the OAuth
			// callback has something to link the token to. entity_id will be
			// auto-populated from the callback when the provider has entity_id_source
			// configured.
			let mappingId = org.mapping?.id;
			if (!mappingId) {
				try {
					const created = await createMappingMutation.mutateAsync({
						params: { path: { integration_id: integrationId } },
						body: {
							organization_id: org.id,
							entity_id: org.formData.entity_id ?? "",
							entity_name: org.formData.entity_name ?? "",
						},
					});
					mappingId = created.id;
				} catch {
					toast.error(
						"Failed to create mapping for OAuth connection",
					);
					return;
				}
			}

			const response = await authorizeMappingMutation.mutateAsync({
				params: {
					path: {
						integration_id: integrationId,
						mapping_id: mappingId,
					},
				},
				body: { redirect_uri: redirectUri },
			});

			// Match the integration-level Connect: open in a centered popup so the
			// user stays on the integration page and the existing
			// postMessage(oauth_success) listener refreshes state on close.
			const width = 600;
			const height = 700;
			const left = window.screenX + (window.outerWidth - width) / 2;
			const top = window.screenY + (window.outerHeight - height) / 2;
			window.open(
				response.authorization_url,
				"oauth_popup",
				`width=${width},height=${height},left=${left},top=${top},scrollbars=yes`,
			);
		} catch {
			toast.error("Failed to start OAuth connection");
		} finally {
			clearPendingMappingAction(pendingAction);
		}
	};

	const handleDisconnectMapping = async (org: OrgWithMapping) => {
		if (!integrationId || !canManageMapping(org.id)) return;
		if (pendingMappingActionRef.current) return;
		const mappingId = org.mapping?.id;
		if (!mappingId) return;
		const pendingAction: PendingMappingAction = {
			orgId: org.id,
			action: "disconnect",
		};
		setPendingMappingAction(pendingAction);
		try {
			await disconnectMappingMutation.mutateAsync({
				params: {
					path: {
						integration_id: integrationId,
						mapping_id: mappingId,
					},
				},
			});
			toast.success("OAuth connection disconnected");
		} catch {
			toast.error("Failed to disconnect OAuth connection");
		} finally {
			clearPendingMappingAction(pendingAction);
		}
	};

	const handleRefreshMapping = async (org: OrgWithMapping) => {
		if (!integrationId || !canManageMapping(org.id)) return;
		if (pendingMappingActionRef.current) return;
		const mappingId = org.mapping?.id;
		if (!mappingId) return;
		const pendingAction: PendingMappingAction = {
			orgId: org.id,
			action: "refresh",
		};
		setPendingMappingAction(pendingAction);
		try {
			await refreshMappingMutation.mutateAsync({
				params: {
					path: {
						integration_id: integrationId,
						mapping_id: mappingId,
					},
				},
			});
			toast.success("Token refreshed");
		} catch (err) {
			const msg =
				(err as { detail?: string } | undefined)?.detail ??
				"Failed to refresh token";
			toast.error(msg);
		} finally {
			clearPendingMappingAction(pendingAction);
		}
	};

	const handleDeleteMappingConfirm = async () => {
		const org = deleteMappingConfirm;
		if (!integrationId || !org?.mapping || !canManageMapping(org.id))
			throw new Error("Mapping unavailable");
		await deleteMutation.mutateAsync({
			params: {
				path: {
					integration_id: integrationId,
					mapping_id: org.mapping.id,
				},
			},
		});
		toast.success(`Mapping deleted for ${org.name}`);
	};

	// Handle main integration OAuth connect
	const handleIntegrationOAuthConnect = async () => {
		if (
			!canManageDefinitions ||
			!integration?.has_oauth_config ||
			!integrationId
		)
			return;

		const redirectUri = `${window.location.origin}/oauth/callback/${integrationId}`;

		authorizeMutation.mutate({
			params: {
				path: { connection_name: integrationId },
				query: { redirect_uri: redirectUri },
			},
		});
	};

	// Handle main integration OAuth refresh
	const handleIntegrationOAuthRefresh = async () => {
		if (
			!canManageDefinitions ||
			!integration?.has_oauth_config ||
			!integrationId
		)
			return;

		try {
			await refreshMutation.mutateAsync({
				params: { path: { connection_name: integrationId } },
			});
			refetchIntegration();
		} catch {
			// Error is already handled by the mutation's onError
		}
	};

	// Handle OAuth config deletion
	const handleDeleteOAuthConfig = async () => {
		if (!canManageDefinitions || !integrationId)
			throw new Error("Integration unavailable");
		await deleteOAuthMutation.mutateAsync({
			params: { path: { connection_name: integrationId } },
		});
	};

	const handleOpenConfigDialog = (orgId: string) => {
		if (!canManageMapping(orgId)) return;
		const org = orgsWithMappings.find((o) => o.id === orgId);
		if (org) {
			setSelectedOrgForConfig(org);
			setConfigDialogOpen(true);
		}
	};

	const handleSaveOrgConfig = async (
		config: Record<string, unknown>,
		connectionFieldOverrides: Record<string, string>,
	) => {
		if (
			!selectedOrgForConfig ||
			!integrationId ||
			!canManageMapping(selectedOrgForConfig.id)
		)
			return;

		const plan = planOrgConfigSave(
			selectedOrgForConfig,
			config,
			connectionFieldOverrides,
		);
		if (plan.kind === "noop") return;
		if (plan.kind === "create") {
			// No mapping row yet — create one carrying the overrides so
			// unmapped orgs can still hold per-org config (entity_id may
			// stay empty until the org is mapped to an external entity).
			await createMappingMutation.mutateAsync({
				params: { path: { integration_id: integrationId } },
				body: plan.body,
			});
		} else {
			await updateMutation.mutateAsync({
				params: {
					path: {
						integration_id: integrationId,
						mapping_id: plan.mapping_id,
					},
				},
				body: plan.body,
			});
		}
		toast.success(`Configuration saved for ${selectedOrgForConfig.name}`);
		// Cache invalidation in useCreateMapping/useUpdateMapping handles refetch
	};

	// Configuration Defaults Dialog handlers
	const handleOpenDefaultsDialog = () => {
		if (!canManageDefinitions) return;
		setDefaultsError(null);
		if (!integration?.config_schema) return;
		// Initialize form with current default values from config_defaults
		const currentDefaults: Record<string, unknown> = {};
		integration.config_schema.forEach((field) => {
			currentDefaults[field.key] =
				integration.config_defaults?.[field.key] ?? "";
		});
		setDefaultsFormValues(currentDefaults);
		setDefaultsDialogOpen(true);
	};

	const handleSaveDefaults = async () => {
		if (
			!canManageDefinitions ||
			!integrationId ||
			!integration?.config_schema ||
			updateConfigMutation.isPending
		)
			return;
		setDefaultsError(null);

		// Validate form values before save
		const validationErrors: string[] = [];
		for (const field of integration.config_schema) {
			const value = defaultsFormValues[field.key];

			// Skip empty values (they're allowed)
			if (value === "" || value === null || value === undefined) {
				continue;
			}

			// Validate int fields
			if (field.type === "int") {
				const numValue =
					typeof value === "string" ? Number(value) : value;
				if (
					!Number.isSafeInteger(numValue) ||
					(typeof value === "string" &&
						!/^[+-]?\d+$/.test(value.trim()))
				) {
					validationErrors.push(
						`${field.key} must be a valid integer`,
					);
				}
			}

			// Validate JSON fields
			if (field.type === "json") {
				if (typeof value === "string") {
					try {
						JSON.parse(value);
					} catch {
						validationErrors.push(
							`${field.key} must be valid JSON`,
						);
					}
				}
			}
		}

		if (validationErrors.length > 0) {
			setDefaultsError(validationErrors.join(", "));
			return;
		}

		try {
			// Build config object from form values
			const config: Record<string, unknown> = {};
			for (const [key, value] of Object.entries(defaultsFormValues)) {
				// Only include non-empty values
				if (value !== "" && value !== null && value !== undefined) {
					config[key] =
						integration.config_schema.find(
							(field) => field.key === key,
						)?.type === "int"
							? Number(value)
							: value;
				}
			}

			await updateConfigMutation.mutateAsync({
				params: { path: { integration_id: integrationId } },
				body: { config },
			});

			toast.success("Configuration defaults updated");
			setDefaultsDialogOpen(false);
		} catch {
			setDefaultsError(
				"Unable to save configuration defaults. Your values are retained; try saving again.",
			);
		}
	};

	const handleAcceptSuggestion = async (orgId: string) => {
		const suggestion = acceptSuggestion(orgId);
		if (suggestion) {
			try {
				await saveMappings([
					{
						organization_id: orgId,
						entity_id: suggestion.entityId,
						entity_name: suggestion.entityName,
					},
				]);
			} catch {
				toast.error("Failed to save mapping");
			}
		}
	};

	const handleAcceptAllSuggestions = async () => {
		const suggestions = acceptAll();
		if (suggestions.length === 0) return;
		try {
			await saveMappings(
				suggestions.map((s) => ({
					organization_id: s.organizationId,
					entity_id: s.entityId,
					entity_name: s.entityName,
				})),
			);
		} catch {
			toast.error("Failed to save mappings");
		}
	};

	// Handle test connection
	const handleTestConnection = async () => {
		if (!integrationId || !canTestAt(testOrgId)) return;

		setTestResult(null);

		try {
			const result = await testMutation.mutateAsync({
				params: { path: { integration_id: integrationId } },
				body: { organization_id: testOrgId, endpoint: testEndpoint },
			});
			setTestResult(result);
		} catch {
			setTestResult({
				success: false,
				message:
					"Unable to test the connection. Check the endpoint and try again.",
			});
		}
	};

	const handleOpenTestDialog = () => {
		if (!canTestAt(null) && testableOrganizations.length === 0) return;
		setTestOrgId(
			canTestAt(null) ? null : (testableOrganizations[0]?.id ?? null),
		);
		setTestEndpoint("/");
		setTestResult(null);
		setTestDialogOpen(true);
	};

	const handleSaveNotes = async (notes: string | null) => {
		if (!definitionId || !canManageDefinitions) return;
		await updateIntegrationMutation.mutateAsync({
			params: { path: { integration_id: definitionId } },
			body: { notes },
		});
		setNotesDialogOpen(false);
		toast.success("Setup instructions saved");
	};

	const handleExport = async () => {
		if (!definitionId || !canExport || isExporting) return;
		setIsExporting(true);
		try {
			await exportEntities("integrations", [definitionId]);
			toast.success("Export downloaded");
		} catch {
			toast.error("Export failed");
		} finally {
			setIsExporting(false);
		}
	};

	const isLoading = isLoadingIntegration || isLoadingOrgs || isLoadingInstances;

	if (isLoading) {
		return (
			<div
				role="status"
				aria-label="Loading integration"
				className="space-y-6"
			>
				<Skeleton className="h-12 w-64 max-w-full" />
				<Skeleton className="h-64 w-full" />
			</div>
		);
	}

	if (isIntegrationError && !integration) {
		return (
			<div className="space-y-4">
				<IntegrationReadError
					resource="integration"
					cached={false}
					pending={isFetchingIntegration}
					onRetry={() => {
						void refetchIntegration();
					}}
				/>
				<Button asChild variant="outline" className="min-h-11">
					<Link to="/integrations">Back to Integrations</Link>
				</Button>
			</div>
		);
	}

	if (!integration) {
		return (
			<div className="flex flex-col items-center justify-center py-12">
				<XCircle className="h-12 w-12 text-destructive" />
				<h3 className="mt-4 text-lg font-semibold">
					Integration not found
				</h3>
				<Button asChild variant="outline" className="mt-4 min-h-11">
					<Link to="/integrations">Back to Integrations</Link>
				</Button>
			</div>
		);
	}

	const isSelectedInstanceInDefinition =
		integration.definition_id === definitionId &&
		instances.some((instance) => instance.id === integration.id);
	if (!isSelectedInstanceInDefinition) {
		return (
			<div className="flex flex-col items-center justify-center py-12">
				<XCircle className="h-12 w-12 text-destructive" />
				<h3 className="mt-4 text-lg font-semibold">
					Connection instance not found
				</h3>
				<p className="mt-2 text-sm text-muted-foreground">
					This connection instance does not belong to this integration.
				</p>
				<Button asChild variant="outline" className="mt-4 min-h-11">
					<Link to={`/integrations/${definitionId}`}>
						Back to the default instance
					</Link>
				</Button>
			</div>
		);
	}

	const overviewProps: IntegrationOverviewProps = {
		integration,
		oauthConfig,
		isOAuthConnected,
		isOAuthExpired,
		isOAuthExpiringSoon,
		canUseAuthCodeFlow,
		onOpenDefaultsDialog: handleOpenDefaultsDialog,
		onOAuthConnect: handleIntegrationOAuthConnect,
		onOAuthRefresh: handleIntegrationOAuthRefresh,
		onEditOAuthConfig: () => setEditingOAuthConfig(true),
		onDeleteOAuthConfig: () => setDeleteOAuthDialogOpen(true),
		onCreateOAuthConfig: () => setOAuthConfigDialogOpen(true),
		isAuthorizePending: authorizeMutation.isPending,
		isRefreshPending: refreshMutation.isPending,
		canManageDefinitions,
		isBifrostClientIdentity,
	};
	const instanceContext = `${integration.name} · ${integration.is_default_instance ? "Default" : integration.instance_name}`;

	return (
		<PageWorkspace>
			<IntegrationPageHeader
				name={integration.name}
				instanceSelector={
					instances.length > 0 ? (
						<IntegrationInstanceSelector
							instances={instances}
							selectedInstanceId={selectedInstanceId}
							onSelect={selectInstance}
							onAddInstance={() => setAddInstanceOpen(true)}
							onManageInstances={() => setManageInstancesOpen(true)}
							canManageInstances={canManageDefinitions}
							disabled={isSavingInstanceData}
						/>
					) : undefined
				}
				onTest={handleOpenTestDialog}
				onGenerateSDK={() => {
					if (canManageDefinitions) setGenerateSDKDialogOpen(true);
				}}
				onEdit={() => {
					if (canManageDefinitions) setEditDialogOpen(true);
				}}
				onConfigureInstance={() => {
					if (canManageDefinitions) setInstanceSettingsOpen(true);
				}}
				onExport={() => void handleExport()}
				canExport={canExport}
				hasSetupNotes={Boolean(integration.notes)}
				showSetupNotes={showSetupNotes}
				onToggleSetupNotes={() => setShowSetupNotes((value) => !value)}
				onAddSetupNotes={() => setNotesDialogOpen(true)}
				canTestConnection={
					canTestAt(null) || testableOrganizations.length > 0
				}
				canManageDefinitions={canManageDefinitions}
				status={<IntegrationStatusChips {...overviewProps} />}
				workflowActions={<IntegrationWorkflowLinks compactOnMobile key={definitionId} integrationName={integration.name} integrationId={definitionId} savedLinks={integration.workflow_links ?? []} canManage={canManageDefinitions} />}
			/>
			<PageScrollArea key={selectedInstanceId} className="space-y-6 lg:flex lg:flex-col lg:gap-6 lg:space-y-0">
				{isIntegrationError && (
					<IntegrationReadError
						resource="integration"
						cached
						pending={isFetchingIntegration}
						onRetry={() => {
							void refetchIntegration();
						}}
					/>
				)}
				{isOrgsError && (
					<IntegrationReadError
						resource="organizations"
						cached
						pending={isFetchingOrgs}
						onRetry={() => {
							void refetchOrgs();
						}}
					/>
				)}
				<IntegrationSetupNotesContext
					notes={showSetupNotes ? integration.notes : null}
					canEdit={canManageDefinitions && showSetupNotes}
					onEdit={() => setNotesDialogOpen(true)}
				>
				<IntegrationOAuthAlert {...overviewProps} />

				{/* Tabs for Mappings and Config Overrides */}
				<Tabs
					defaultValue="mappings"
					className="flex min-h-0 flex-col gap-4"
				>
					<TabsList
						variant="line"
						aria-label="Integration views"
						className="grid grid-cols-2 w-full group-data-horizontal/tabs:h-auto sm:w-fit"
					>
						<TabsTrigger
							className="h-auto min-h-11 whitespace-normal"
							value="mappings"
						>
							Mappings
						</TabsTrigger>
						<TabsTrigger
							className="h-auto min-h-11 whitespace-normal"
							value="config-overrides"
						>
							Config Overrides
						</TabsTrigger>
					</TabsList>

					<TabsContent
						value="mappings"
						className="flex min-h-0 flex-col"
					>
						<div className="min-w-0">
							{mappingSaveError && (
								<div
									role="alert"
									className="mb-4 flex flex-col items-start justify-between gap-3 sm:flex-row sm:items-center rounded-[var(--bf-radius-control)] border border-destructive/20 bg-destructive/10 p-4 text-sm"
								>
									<p className="min-w-0 flex-1">
										{mappingSaveError}
									</p>
									{failedMappingBatch && (
										<Button
											type="button"
											variant="outline"
											className="min-h-11"
											disabled={batchMutation.isPending}
											onClick={() => {
												void saveMappings(
													failedMappingBatch,
												);
											}}
										>
											Retry mapping save
										</Button>
									)}
								</div>
							)}
							<fieldset
								disabled={batchMutation.isPending}
								className="min-w-0"
							>
								{batchMutation.isPending && (
									<p
										role="status"
										className="mb-3 text-sm text-muted-foreground"
									>
										Saving mappings…
									</p>
								)}
								<IntegrationMappingsTab
									orgsWithMappings={orgsWithMappings}
									entities={entities}
									isLoadingEntities={isLoadingEntities}
									isEntitiesError={isEntitiesError}
									isFetchingEntities={isFetchingEntities}
									onRetryEntities={() => {
										void refetchEntities();
									}}
									hasDataProvider={
										!!integration.list_entities_data_provider_id
									}
									hasOAuth={
										!!integration.has_oauth_config &&
										!isWorkloadIdentity &&
										!isBifrostClientIdentity
									}
									configSchema={
										integration?.config_schema || []
									}
									configDefaults={
										integration?.config_defaults
									}
									autoMatchSuggestions={autoMatchSuggestions}
									matchStats={matchStats}
									isMatching={isMatching}
									isDeletePending={deleteMutation.isPending}
									canManageMapping={canManageMapping}
									canManageAllMappings={canManageAllMappings}
									onRunAutoMatch={runAutoMatch}
									onAcceptAllSuggestions={
										handleAcceptAllSuggestions
									}
									onClearSuggestions={clearSuggestions}
									onAcceptSuggestion={handleAcceptSuggestion}
									onRejectSuggestion={rejectSuggestion}
									onUpdateOrgMapping={handleEntitySelect}
									onOpenConfigDialog={handleOpenConfigDialog}
									onDeleteMapping={handleDeleteMappingClick}
									onConnectMapping={handleConnectMapping}
									onDisconnectMapping={
										handleDisconnectMapping
									}
									onRefreshMapping={handleRefreshMapping}
									pendingMappingAction={pendingMappingAction}
								/>
							</fieldset>
						</div>
					</TabsContent>

					<TabsContent
						value="config-overrides"
						className="flex min-h-0 flex-1 flex-col"
					>
						<Card>
							<CardHeader>
								<CardTitle>Configuration Overrides</CardTitle>
								<CardDescription>
									Manage organization-specific configuration
									overrides
								</CardDescription>
							</CardHeader>
							<CardContent>
								<ConfigOverridesTab
									orgsWithMappings={orgsWithMappings}
									configSchema={
										integration?.config_schema || []
									}
									integrationId={integrationId || ""}
									canManageMapping={canManageMapping}
								/>
							</CardContent>
						</Card>
					</TabsContent>
				</Tabs>
				</IntegrationSetupNotesContext>
			</PageScrollArea>

			{/* OAuth Configuration Dialog (Create) */}
			{canManageDefinitions && integrationId && (
				<CreateOAuthConnectionDialog
					open={oauthConfigDialogOpen}
					onOpenChange={setOAuthConfigDialogOpen}
					integrationId={integrationId}
					notes={integration.notes}
					instanceContext={instanceContext}
					personalOAuthEnabled={integration.allow_personal_connections}
				/>
			)}

			{/* OAuth Configuration Dialog (Edit) */}
			{canManageDefinitions && integrationId && (
				<CreateOAuthConnectionDialog
					open={editingOAuthConfig}
					onOpenChange={setEditingOAuthConfig}
					integrationId={integrationId}
					editConnectionName={integrationId}
					notes={integration.notes}
					instanceContext={instanceContext}
					personalOAuthEnabled={integration.allow_personal_connections}
				/>
			)}

			{/* Edit Integration Dialog */}
			{canManageDefinitions && (
				<CreateIntegrationDialog
					open={editDialogOpen}
					onOpenChange={setEditDialogOpen}
					editIntegrationId={definitionId}
					initialData={integration}
					scope="definition"
				/>
			)}

			{canManageDefinitions && (
				<CreateIntegrationDialog
					open={instanceSettingsOpen}
					onOpenChange={setInstanceSettingsOpen}
					editIntegrationId={integrationId}
					initialData={integration}
					scope="instance"
				/>
			)}

			{canManageDefinitions && (
				<IntegrationSetupNotesDialog
					open={notesDialogOpen}
					onOpenChange={setNotesDialogOpen}
					notes={integration.notes}
					onSave={handleSaveNotes}
					isSaving={updateIntegrationMutation.isPending}
				/>
			)}

			{/* Org Config Dialog */}
			{selectedOrgForConfig &&
				canManageMapping(selectedOrgForConfig.id) && (
					<OrgConfigDialog
						open={configDialogOpen}
						onOpenChange={setConfigDialogOpen}
						orgId={selectedOrgForConfig.id}
						orgName={selectedOrgForConfig.name}
						configSchema={integration?.config_schema || []}
						currentConfig={selectedOrgForConfig.formData.config}
						connectionFields={integration?.connection_fields || []}
						currentConnectionFieldOverrides={
							selectedOrgForConfig.mapping?.connection_field_overrides || {}
						}
						onSave={handleSaveOrgConfig}
						notes={integration?.notes}
					/>
				)}

			{/* Configuration Defaults Dialog */}
			{canManageDefinitions && (
				<IntegrationDefaultsDialog
					error={defaultsError}
					open={defaultsDialogOpen}
					onOpenChange={setDefaultsDialogOpen}
					configSchema={integration?.config_schema || []}
					formValues={defaultsFormValues}
					onFormValuesChange={setDefaultsFormValues}
					onSave={handleSaveDefaults}
					isSaving={updateConfigMutation.isPending}
					notes={integration?.notes}
					instanceContext={instanceContext}
				/>
			)}

			{deleteMappingConfirm &&
				canManageMapping(deleteMappingConfirm.id) && (
					<IntegrationDeleteDialog
						open
						onOpenChange={(open) => {
							if (!open) setDeleteMappingConfirm(null);
						}}
						title="Delete Mapping"
						onConfirm={handleDeleteMappingConfirm}
					>
						Delete the mapping for{" "}
						<strong>{deleteMappingConfirm.name}</strong>? This
						removes the organization's integration configuration and
						cannot be undone.
					</IntegrationDeleteDialog>
				)}
			{canManageDefinitions && (
				<IntegrationDeleteDialog
					open={deleteOAuthDialogOpen}
					onOpenChange={setDeleteOAuthDialogOpen}
					title="Delete OAuth Configuration"
					onConfirm={handleDeleteOAuthConfig}
				>
					Delete the OAuth configuration for{" "}
					<strong>{integration?.name}</strong>? This removes the OAuth
					connection and stored tokens and cannot be undone.
				</IntegrationDeleteDialog>
			)}

			{/* Generate SDK Dialog */}
			{canManageDefinitions && definitionId && (
				<GenerateSDKDialog
					open={generateSDKDialogOpen}
					onOpenChange={setGenerateSDKDialogOpen}
					integrationId={definitionId}
					integrationName={integration?.name || ""}
					hasOAuth={integration?.has_oauth_config || false}
				/>
			)}

			{/* Test Connection Dialog */}
			<IntegrationTestPanel
				open={testDialogOpen}
				onOpenChange={setTestDialogOpen}
				testOrgId={testOrgId}
				onTestOrgIdChange={setTestOrgId}
				testEndpoint={testEndpoint}
				onTestEndpointChange={setTestEndpoint}
				testResult={testResult}
				onClearResult={() => setTestResult(null)}
				onTest={handleTestConnection}
				isTestPending={testMutation.isPending}
				canTestAt={canTestAt}
				testableOrganizations={testableOrganizations}
			/>
			{canManageDefinitions && (
				<AddIntegrationInstanceDialog
					open={addInstanceOpen}
					onOpenChange={setAddInstanceOpen}
					onCreate={createInstance}
				/>
			)}
			{canManageDefinitions && (
				<ManageIntegrationInstancesDialog
					open={manageInstancesOpen}
					onOpenChange={setManageInstancesOpen}
					instances={instances}
					onRename={renameInstance}
					onDelete={deleteInstance}
				/>
			)}
		</PageWorkspace>
	);
}
