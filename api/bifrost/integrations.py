"""
Integrations SDK for Bifrost.

Provides Python API for integration management and OAuth configuration.

All methods are async and must be awaited.
"""

from __future__ import annotations

from typing import Literal

from ._errors import UserError
from .client import get_client, raise_for_status_with_detail
from .models import IntegrationData, IntegrationMappingFindResult, IntegrationMappingResponse
from ._context import resolve_scope, _execution_context


def _current_context():
    """Return the active ExecutionContext, or None if not in a workflow execution."""
    return _execution_context.get()


def _parse_integration_data(result: dict) -> IntegrationData:
    """Validate one integration payload and register its secrets.

    Shared by the HTTP and engine-local paths so decrypted OAuth tokens
    and secret config values are scrubbed from outputs identically.
    """
    from ._context import register_secret

    data = IntegrationData.model_validate(result)
    if data.oauth is not None:
        for secret_field in (data.oauth.access_token, data.oauth.refresh_token, data.oauth.client_secret):
            if secret_field:
                register_secret(secret_field)
    if data.config_secret_keys:
        for key in data.config_secret_keys:
            val = data.config.get(key)
            if val:
                register_secret(str(val))
    return data


def _validate_mapping_instance(
    mapping: IntegrationMappingResponse, instance: str | None
) -> IntegrationMappingResponse:
    """Reject old-server/default responses for an explicitly named request."""
    if instance is not None and mapping.instance_key != instance:
        raise RuntimeError("Integration response did not resolve the requested instance")
    return mapping


class integrations:
    """
    Integration management operations.

    Allows workflows to retrieve integration configurations and mappings.

    All methods are async - await is required.
    """

    @staticmethod
    async def get(
        name: str,
        scope: str | None = None,
        oauth_scope: str | None = None,
        *,
        instance: str | None = None,
        on_missing: Literal["fail", "default"] = "fail",
        personal: bool = False,
    ) -> IntegrationData | None:
        """
        Get integration configuration for an organization.

        Sends the ordinary HTTP request through the shared ``BifrostClient``:
        over the worker's private Unix socket when the engine injected one,
        and over the network API otherwise. Same path, body, bearer token,
        and error handling as every other SDK request; a local failure raises
        and never falls back to the network API.

        Returns the integration data including entity ID, configuration,
        and full OAuth details with decrypted credentials.

        When an org-specific mapping exists, returns that mapping's data.
        When no mapping exists, falls back to integration-level defaults.

        Args:
            name: Integration name
            scope: Organization scope override. Omit to use the execution
                context org (with automatic global fallback via cascade).
                Pass an org UUID to target a specific org (provider orgs only).
                Pass None explicitly for global scope (integration defaults).
            oauth_scope: Override OAuth scope for token request. When provided,
                triggers a fresh token fetch for client_credentials flows.
                Useful for accessing different resources with the same credentials.
                Example: "https://outlook.office365.com/.default" for Exchange API.
            personal: Require the current interactive user's personal OAuth
                credential. This never falls back to a shared service account.

        Returns:
            IntegrationData | None: Integration data with attributes:
                - integration_id: str - UUID of the integration
                - entity_id: str | None - External entity ID (from mapping or default_entity_id)
                - entity_name: str | None - Display name for the mapped entity
                - config: dict[str, Any] - Configuration (org overrides + defaults)
                - oauth: OAuthCredentials | None - OAuth data with attributes:
                    - connection_name: str
                    - client_id: str
                    - client_secret: str | None (decrypted)
                    - authorization_url: str | None
                    - token_url: str | None (resolved with entity_id)
                    - scopes: list[str]
                    - access_token: str | None (decrypted)
                    - refresh_token: str | None (decrypted)
                    - expires_at: str | None (ISO format)
            Returns None if integration not found.

        Example:
            >>> from bifrost import integrations
            >>> integration = await integrations.get("HaloPSA")
            >>> if integration:
            ...     tenant_id = integration.entity_id
            ...     if integration.oauth:
            ...         client_id = integration.oauth.client_id
            ...         refresh_token = integration.oauth.refresh_token
            >>> # Get integration for specific org (provider orgs only)
            >>> org_int = await integrations.get("HaloPSA", scope="org-uuid-here")
            >>> # Get Exchange token (different scope than default Graph)
            >>> exchange = await integrations.get(
            ...     "Microsoft", scope="org-uuid",
            ...     oauth_scope="https://outlook.office365.com/.default"
            ... )
        """
        effective_scope = resolve_scope(scope)
        client = get_client()
        request_data = {"name": name, "scope": effective_scope}
        if instance is not None:
            request_data["instance"] = instance
            request_data["on_missing"] = on_missing
        if oauth_scope:
            request_data["oauth_scope"] = oauth_scope
        if personal:
            request_data["personal"] = True
        # Carry the solution install id (F2 pattern, mirrors tables.py): when this
        # execution belongs to a solution that DECLARED this integration, the server
        # escalates a missing integration to a 424 instead of a silent None.
        ctx = _current_context()
        solution_id = getattr(ctx, "solution_id", None) if ctx is not None else None
        if solution_id:
            request_data["solution"] = str(solution_id)
        response = await client.engine_request(
            "POST",
            "/api/sdk/integrations/instances/get" if instance is not None else "/api/sdk/integrations/get",
            json=request_data,
            retry_transient=True,
        )

        if response.status_code == 200:
            result = response.json()
            if result is None:
                return None
            data = _parse_integration_data(result)
            # Old servers ignore unknown selectors. Never accept their default
            # connection as a named connection's credentials.
            expected_key = "default" if on_missing == "default" and data.instance_key == "default" else instance
            if instance is not None and data.instance_key != expected_key:
                raise RuntimeError("Integration response did not resolve the requested instance")
            return data
        raise_for_status_with_detail(response)
        raise AssertionError("unreachable")

    @staticmethod
    async def list_mappings(
        name: str,
        scope: str | None = None,
        *,
        instance: str | None = None,
    ) -> list[IntegrationMappingResponse] | None:
        """
        List the mappings for an integration that you may read.

        Sends the ordinary HTTP request through the shared ``BifrostClient``:
        over the worker's private Unix socket when the engine injected one,
        and over the network API otherwise. A local failure raises and never
        falls back to the network API.

        The result is every mapping whose organization the run user may read
        with Integrations Read, the same set the REST mapping list returns.
        Use ``get_mapping`` for one organization's mapping.

        Args:
            name: Integration name
            scope: Accepted for existing callers and ignored; any value lists
                every mapping you may read.

        Returns:
            list[IntegrationMappingResponse] | None: List of mappings.
            Returns None if integration not found.

        Example:
            >>> from bifrost import integrations
            >>> mappings = await integrations.list_mappings("Microsoft Partner")
            >>> if mappings:
            ...     for mapping in mappings:
            ...         org_id = mapping.organization_id
            ...         tenant_id = mapping.entity_id
        """
        client = get_client()
        response = await client.engine_request(
            "POST",
            "/api/sdk/integrations/instances/list_mappings" if instance is not None else "/api/sdk/integrations/list_mappings",
            json={"name": name, **({"instance": instance} if instance is not None else {})},
            retry_transient=True,
        )

        if response.status_code == 200:
            json_result = response.json()
            if json_result is None:
                return None
            # API returns {"items": [...]} structure
            items = json_result.get("items", [])
            # Convert to IntegrationMappingResponse models
            return [
                _validate_mapping_instance(IntegrationMappingResponse.model_validate(item), instance)
                for item in items
            ]
        raise_for_status_with_detail(response)
        raise AssertionError("unreachable")

    @staticmethod
    async def get_mapping(
        name: str,
        scope: str | None = None,
        entity_id: str | None = None,
        *,
        instance: str | None = None,
    ) -> IntegrationMappingResponse | None:
        """
        Get a specific mapping by organization scope or entity ID.

        Sends the ordinary HTTP request through the shared ``BifrostClient``:
        over the worker's private Unix socket when the engine injected one,
        and over the network API otherwise. A local failure raises and never
        falls back to the network API.

        Args:
            name: Integration name
            scope: Organization scope - can be:
                - None: Use execution context default org
                - org UUID string: Target specific organization
            entity_id: External entity ID (to look up mapping by entity)

        Returns:
            IntegrationMappingResponse | None: Mapping data with attributes:
                - id: str - Mapping UUID
                - integration_id: str - Associated integration ID
                - organization_id: str - Organization ID
                - entity_id: str - External entity ID
                - entity_name: str | None - Display name
                - oauth_token_id: str | None - Per-org OAuth token override ID
                - config: dict - Organization-specific config
                - created_at: datetime - Creation timestamp
                - updated_at: datetime - Last update timestamp
            Returns None if mapping not found.

        Example:
            >>> from bifrost import integrations
            >>> # Get by scope (org_id)
            >>> mapping = await integrations.get_mapping("HaloPSA", scope="org-123")
            >>> # Get by entity_id
            >>> mapping = await integrations.get_mapping("HaloPSA", entity_id="tenant-456")
        """
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            "/api/sdk/integrations/instances/get_mapping" if instance is not None else "/api/sdk/integrations/get_mapping",
            json={"name": name, "scope": effective_scope, "entity_id": entity_id, **({"instance": instance} if instance is not None else {})},
            retry_transient=True,
        )

        if response.status_code == 200:
            result = response.json()
            if result is None:
                return None
            return _validate_mapping_instance(
                IntegrationMappingResponse.model_validate(result), instance
            )
        raise_for_status_with_detail(response)
        raise AssertionError("unreachable")

    @staticmethod
    async def find_mapping(
        name: str,
        entity_id: str,
        *,
        instance: str | None = None,
    ) -> IntegrationMappingFindResult | None:
        """
        Find one mapping by exact entity ID within authorized reach.

        Sends the ordinary HTTP request through the shared ``BifrostClient``:
        over the worker's private Unix socket when the engine injected one,
        and over the network API otherwise. A local failure raises and never
        falls back to the network API.

        Searches the same permitted set ``list_mappings`` returns, with no
        caller-supplied organization. Returns a discriminated
        unique/ambiguous/not_found_in_authorized_scope result whose receipt
        never claims global absence. Unresolved outcomes perform zero tenant
        actions.

        Args:
            name: Integration name
            entity_id: External entity ID (exact match)

        Returns:
            IntegrationMappingFindResult | None: Discriminated result with
                status, mapping (unique only), and receipt. None when the
                integration is not found.

        Example:
            >>> from bifrost import integrations
            >>> result = await integrations.find_mapping("HaloPSA", entity_id="tenant-456")
            >>> if result and result.status == "unique":
            ...     mapping = result.mapping
        """
        client = get_client()
        response = await client.engine_request(
            "POST",
            "/api/sdk/integrations/instances/find_mapping" if instance is not None else "/api/sdk/integrations/find_mapping",
            json={"name": name, "entity_id": entity_id, **({"instance": instance} if instance is not None else {})},
            retry_transient=True,
        )

        if response.status_code == 200:
            result = response.json()
            if result is None:
                return None
            return IntegrationMappingFindResult.model_validate(result)
        raise_for_status_with_detail(response)
        raise AssertionError("unreachable")

    @staticmethod
    async def require_mapping(
        name: str, entity_id: str, *, instance: str | None = None,
    ) -> IntegrationMappingResponse:
        """Resolve a verified provider entity to one authorized organization.

        Uses exact integration mapping lookup. Global, missing and ambiguous
        mappings cannot route a tenant event. Never changes execution scope.
        """
        if not entity_id.strip():
            raise UserError("An external entity ID is required.")
        result = await integrations.find_mapping(name, entity_id, instance=instance)
        if (
            not result or result.status != "unique" or not result.mapping
            or result.mapping.entity_id != entity_id
            or not result.mapping.organization_id
        ):
            raise UserError("Expected one authorized organization mapping.")
        return _validate_mapping_instance(result.mapping, instance)

    @staticmethod
    async def upsert_mapping(
        name: str,
        scope: str,
        entity_id: str,
        entity_name: str | None = None,
        config: dict | None = None,
        *,
        instance: str | None = None,
    ) -> IntegrationMappingResponse:
        """
        Create or update a mapping for an organization.

        Sends the ordinary HTTP request through the shared ``BifrostClient``:
        over the worker's private Unix socket when the engine injected one,
        and over the network API otherwise. Same ``RuntimeError`` mapping on
        a non-200 as the network path. A local attempt never falls back to
        HTTP — failures raise loudly (a write may already have committed, so
        a retry could double-apply).

        If a mapping already exists for the org, updates it.
        Otherwise creates a new mapping.

        Args:
            name: Integration name
            scope: Organization ID (required - the org to create mapping for)
            entity_id: External entity ID (e.g., tenant ID)
            entity_name: Optional display name for the entity
            config: Optional org-specific configuration overrides

        Returns:
            IntegrationMappingResponse: Created or updated mapping

        Raises:
            RuntimeError: If integration not found or operation fails

        Example:
            >>> from bifrost import integrations
            >>> mapping = await integrations.upsert_mapping(
            ...     "HaloPSA",
            ...     scope="org-123",
            ...     entity_id="tenant-456",
            ...     entity_name="Customer A",
            ...     config={"api_url": "https://customer-a.halopsa.com"}
            ... )
        """
        # Resolve SDK-side: the workflow engine authenticates the API as
        # the sentinel superuser, so the API-side C2 gate ALWAYS passes.
        # The SDK-side ``resolve_scope`` is what enforces "this workflow's
        # actual caller is allowed to mutate that org's mapping."
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            "/api/sdk/integrations/instances/upsert_mapping" if instance is not None else "/api/sdk/integrations/upsert_mapping",
            json={
                "name": name,
                "scope": effective_scope,
                "entity_id": entity_id,
                "entity_name": entity_name,
                "config": config,
                **({"instance": instance} if instance is not None else {}),
            }
        )

        if response.status_code == 200:
            return _validate_mapping_instance(
                IntegrationMappingResponse.model_validate(response.json()), instance
            )
        else:
            error_detail = response.text
            raise RuntimeError(f"Failed to upsert mapping: {response.status_code} - {error_detail}")

    @staticmethod
    async def delete_mapping(name: str, scope: str, *, instance: str | None = None) -> bool:
        """
        Delete a mapping for an organization.

        Sends the ordinary HTTP request through the shared ``BifrostClient``:
        over the worker's private Unix socket when the engine injected one,
        and over the network API otherwise. A local failure raises and never
        falls back to the network API.

        Args:
            name: Integration name
            scope: Organization ID (the org whose mapping to delete)

        Returns:
            bool: True if deleted, False if mapping was not found

        Example:
            >>> from bifrost import integrations
            >>> deleted = await integrations.delete_mapping("HaloPSA", scope="org-123")
        """
        # See upsert_mapping above for why the SDK-side resolve is the
        # real security boundary under engine-sentinel auth.
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            "/api/sdk/integrations/instances/delete_mapping" if instance is not None else "/api/sdk/integrations/delete_mapping",
            json={"name": name, "scope": effective_scope, **({"instance": instance} if instance is not None else {})},
        )

        if response.status_code == 200:
            return response.json().get("deleted", False)
        raise_for_status_with_detail(response)
        raise AssertionError("unreachable")
