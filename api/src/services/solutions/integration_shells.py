"""Never-clobber global integration shells for declared connections.

Both managed Solution deploys and workspace bundle imports create the same
thing: an EMPTY global ``Integration`` (+ config schema + OAuth skeleton) for
any declared connection whose integration doesn't exist yet. An existing
integration is never touched — it may carry the admin's real credentials and
org mappings, which a package must never clobber. The shell gives the admin a
pre-wired place to enter credentials.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def upsert_integration_shells(
    db: AsyncSession, connection_schemas: list[dict[str, Any]] | tuple[dict[str, Any], ...],
) -> int:
    """Create missing global integration shells; return how many were created."""
    from src.models.contracts.integrations import IntegrationUpdate
    from src.models.orm.integrations import Integration, IntegrationConfigSchema
    from src.models.orm.oauth import OAuthProvider

    created = 0
    for decl in connection_schemas:
        # External MCP servers have a different, organization-scoped setup
        # lifecycle. Never manufacture an Integration shell for their shared
        # natural name just because a Solution declaration uses the same field.
        if decl.get("kind", "integration") != "integration":
            continue
        name = decl["integration_name"]
        template = decl.get("template") or {}
        exists = (
            await db.execute(
                select(Integration).where(
                    Integration.name == name,
                    Integration.is_deleted.is_(False),
                )
            )
        ).scalar_one_or_none()
        if exists is not None:
            continue  # never clobber a configured integration
        integ = Integration(
            name=name,
            workflow_links=[link.model_dump(mode="json") for link in (IntegrationUpdate(workflow_links=template.get("workflow_links") or []).workflow_links or [])],
            connection_fields=list(template.get("connection_fields") or []),
            # A portable declaration may describe personal-ready fields, but
            # enabling per-user credentials is an operator decision on the
            # destination shell.
            allow_personal_connections=False,
            entity_id_name=template.get("entity_id_name"),
        )
        db.add(integ)
        await db.flush()  # need integ.id for the child rows
        for s in template.get("config_schema") or []:
            db.add(
                IntegrationConfigSchema(
                    integration_id=integ.id,
                    key=s["key"],
                    type=s["type"],
                    required=bool(s.get("required")),
                    description=s.get("description"),
                    options=s.get("options"),
                    option_labels=s.get("option_labels"),
                    position=s.get("position", 0),
                )
            )
        oauth = template.get("oauth")
        if oauth:
            # Global shells (organization_id NULL) never collide on provider_name: the unique index (organization_id, provider_name) treats NULLs as distinct in Postgres.
            db.add(
                OAuthProvider(
                    integration_id=integ.id,
                    provider_name=oauth.get("provider_name") or name,
                    display_name=oauth.get("display_name"),
                    oauth_flow_type=oauth.get("oauth_flow_type")
                    or "authorization_code",
                    client_id="",  # empty shell — admin fills credentials
                    encrypted_client_secret=b"",
                    authorization_url=oauth.get("authorization_url"),
                    token_url=oauth.get("token_url"),
                    audience=oauth.get("audience"),
                    entity_id_source=oauth.get("entity_id_source"),
                    scopes=oauth.get("scopes") or [],
                    status="not_connected",
                )
            )
        created += 1
    return created
