"""Administrative connection-field inspection and override management."""

from __future__ import annotations

from uuid import UUID

from .client import get_client, raise_for_status_with_detail
from .models import ConnectionFieldInspection


class connections:
    """Inspect field provenance or replace non-secret overrides.

    ``engine_request`` carries the execution caller's scoped credential over
    the worker-local socket. Its narrow field-only routes apply the same
    persisted-organization checks as the administrative REST routes without
    exposing OAuth or other connection settings to workflow callers.
    """

    @staticmethod
    async def get_mcp(connection_id: UUID | str) -> ConnectionFieldInspection:
        """Return non-secret overrides and effective-source labels for an MCP connection."""
        response = await get_client().engine_request(
            "POST", "/api/sdk/connection-fields/mcp/get", json={"connection_id": str(connection_id)}
        )
        if response.status_code == 200:
            return ConnectionFieldInspection.model_validate(response.json())
        raise_for_status_with_detail(response)
        raise AssertionError("unreachable")

    @staticmethod
    async def update_mcp(
        connection_id: UUID | str, connection_field_overrides: dict[str, str]
    ) -> ConnectionFieldInspection:
        """Replace an MCP connection's non-secret overrides; pass ``{}`` to clear."""
        response = await get_client().engine_request(
            "POST",
            "/api/sdk/connection-fields/mcp/update",
            json={
                "connection_id": str(connection_id),
                "connection_field_overrides": connection_field_overrides,
            },
        )
        if response.status_code == 200:
            return ConnectionFieldInspection.model_validate(response.json())
        raise_for_status_with_detail(response)
        raise AssertionError("unreachable")

    @staticmethod
    async def get_mapping(
        integration_id: UUID | str, mapping_id: UUID | str
    ) -> ConnectionFieldInspection:
        """Return non-secret overrides and effective-source labels for a mapping."""
        response = await get_client().engine_request(
            "POST",
            "/api/sdk/connection-fields/mapping/get",
            json={"integration_id": str(integration_id), "mapping_id": str(mapping_id)},
        )
        if response.status_code == 200:
            return ConnectionFieldInspection.model_validate(response.json())
        raise_for_status_with_detail(response)
        raise AssertionError("unreachable")

    @staticmethod
    async def update_mapping(
        integration_id: UUID | str,
        mapping_id: UUID | str,
        connection_field_overrides: dict[str, str],
    ) -> ConnectionFieldInspection:
        """Replace a mapping's non-secret overrides; pass ``{}`` to clear."""
        response = await get_client().engine_request(
            "POST",
            "/api/sdk/connection-fields/mapping/update",
            json={
                "integration_id": str(integration_id),
                "mapping_id": str(mapping_id),
                "connection_field_overrides": connection_field_overrides,
            },
        )
        if response.status_code == 200:
            return ConnectionFieldInspection.model_validate(response.json())
        raise_for_status_with_detail(response)
        raise AssertionError("unreachable")
