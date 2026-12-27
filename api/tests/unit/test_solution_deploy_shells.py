"""Deploy pre-creates EMPTY integration shells for declared connections.

Task 5: for each declared connection whose global ``Integration`` doesn't yet
exist, deploy CREATES an empty integration shell (Integration row + its
IntegrationConfigSchema rows + an OAuthProvider skeleton with empty
client_id/secret). If the integration already exists, NO-OP — never clobber a
configured integration. The admin then fills in credentials.
"""
from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select

from src.models.orm.config import Config
from src.models.orm.integrations import Integration, IntegrationConfigSchema, IntegrationMapping
from src.models.orm.oauth import OAuthProvider
from src.models.orm.solution_connection_schema import SolutionConnectionSchema
from src.models.orm.solutions import Solution
from src.services.solutions.deploy import SolutionDeployer


@pytest.mark.e2e
class TestSolutionDeployShells:
    async def test_creates_shell_when_absent(self, db_session) -> None:
        db = db_session
        name = f"NewInteg-{uuid4().hex[:8]}"
        decls = [{
            "integration_name": name,
            "template": {
                "name": name,
                "workflow_links": [{
                    "workflow_id": str(uuid4()),
                    "label": "Sync Now",
                    "pinned": True,
                }],
                "connection_fields": [{
                    "key": "tenant", "label": "Tenant", "managed": False,
                    "source_integration": None,
                }],
                "allow_personal_connections": True,
                "entity_id_name": "tenant_id",
                # Destination-specific values must never cross a portable
                # declaration, even if a legacy package supplies them.
                "default_entity_id": "source-tenant",
                "config_schema": [{
                    "key": "url", "type": "string", "required": True,
                    "description": None, "options": ["eu", "us"],
                    "option_labels": {"eu": "Europe", "us": "United States"}, "position": 0,
                }],
                "oauth": {
                    "provider_name": f"p-{name}", "display_name": "P",
                    "oauth_flow_type": "authorization_code",
                    "authorization_url": "https://a", "token_url": "https://t",
                    "audience": None,
                    "token_url_defaults": {"tenant": "source-tenant"},
                    "entity_id_source": None, "scopes": [],
                    "redirect_uri": "https://source.example.test/callback",
                },
            },
        }]
        from src.services.solutions.deploy import SolutionBundle
        from src.services.solutions.export import build_workspace_zip
        from src.services.solutions.zip_install import preview_zip

        package = build_workspace_zip(SolutionBundle(
            solution=Solution(slug="choice-template", name="Choice Template"),
            connection_schemas=decls,
        ))
        restored = preview_zip(package)
        created = await SolutionDeployer(db)._upsert_integration_shells(list(restored.connection_schemas))
        await db.flush()
        assert created == 1

        integ = (await db.execute(
            select(Integration).where(Integration.name == name)
        )).scalar_one()
        assert integ.entity_id_name == "tenant_id"
        assert integ.default_entity_id is None
        assert integ.workflow_links == decls[0]["template"]["workflow_links"]
        assert integ.connection_fields == decls[0]["template"]["connection_fields"]
        assert integ.allow_personal_connections is False

        schema = (await db.execute(
            select(IntegrationConfigSchema).where(
                IntegrationConfigSchema.integration_id == integ.id
            )
        )).scalars().all()
        assert len(schema) == 1
        assert schema[0].key == "url" and schema[0].required is True
        assert schema[0].options == ["eu", "us"]
        assert schema[0].option_labels == {"eu": "Europe", "us": "United States"}

        provider = (await db.execute(
            select(OAuthProvider).where(OAuthProvider.integration_id == integ.id)
        )).scalar_one()
        assert provider.client_id == ""  # empty shell, no secret
        assert provider.encrypted_client_secret == b""
        assert provider.status == "not_connected"
        assert provider.token_url_defaults == {}
        assert provider.redirect_uri is None

    async def test_noop_when_integration_exists(self, db_session) -> None:
        db = db_session
        name = f"Existing-{uuid4().hex[:8]}"
        links = [{"workflow_id": str(uuid4()), "label": "Keep My Shortcut", "pinned": True}]
        existing = Integration(name=name, workflow_links=links)
        db.add(existing)
        await db.flush()
        schema = IntegrationConfigSchema(
            integration_id=existing.id,
            key="configured_endpoint",
            type="string",
        )
        db.add(schema)
        await db.flush()
        db.add_all([
            Config(
                key="configured_endpoint",
                value={"value": "https://configured.example"},
                integration_id=existing.id,
                config_schema_id=schema.id,
                updated_by="test",
            ),
            IntegrationMapping(integration_id=existing.id, entity_id="configured-tenant"),
        ])
        await db.flush()
        created = await SolutionDeployer(db)._upsert_integration_shells(
            [{"integration_name": name, "template": {
                "name": name, "config_schema": [], "oauth": None}}]
        )
        await db.flush()
        assert created == 0  # never clobber

        # The declared shell leaves configured values and mappings intact.
        integ = (await db.execute(
            select(Integration).where(Integration.name == name)
        )).scalar_one()
        assert integ.workflow_links == links
        schema = (await db.execute(
            select(IntegrationConfigSchema).where(
                IntegrationConfigSchema.integration_id == integ.id
            )
        )).scalars().all()
        assert [item.key for item in schema] == ["configured_endpoint"]
        configs = (await db.execute(
            select(Config).where(Config.integration_id == integ.id)
        )).scalars().all()
        assert [item.value for item in configs] == [{"value": "https://configured.example"}]
        mappings = (await db.execute(
            select(IntegrationMapping).where(IntegrationMapping.integration_id == integ.id)
        )).scalars().all()
        assert [item.entity_id for item in mappings] == ["configured-tenant"]
        provider = (await db.execute(
            select(OAuthProvider).where(OAuthProvider.integration_id == integ.id)
        )).scalar_one_or_none()
        assert provider is None

    async def test_creates_clean_shell_when_only_deleted_name_exists(self, db_session) -> None:
        db = db_session
        name = f"Deleted-{uuid4().hex[:8]}"
        deleted = Integration(name=name, is_deleted=True)
        db.add(deleted)
        await db.flush()
        db.add(
            IntegrationConfigSchema(
                integration_id=deleted.id,
                key="retired_endpoint",
                type="string",
            )
        )
        await db.flush()

        created = await SolutionDeployer(db)._upsert_integration_shells(
            [{"integration_name": name, "template": {
                "name": name,
                "config_schema": [{
                    "key": "new_endpoint", "type": "string", "required": True,
                }],
                "oauth": None,
            }}]
        )
        await db.flush()
        assert created == 1

        rows = (await db.execute(
            select(Integration).where(Integration.name == name)
        )).scalars().all()
        assert len(rows) == 2
        fresh = next(row for row in rows if not row.is_deleted)
        assert fresh.id != deleted.id
        schema = (await db.execute(
            select(IntegrationConfigSchema).where(
                IntegrationConfigSchema.integration_id == fresh.id
            )
        )).scalars().all()
        assert [item.key for item in schema] == ["new_endpoint"]

    async def test_intra_bundle_duplicate_name_creates_one(self, db_session) -> None:
        # The same declaration twice in one bundle dedups to a single shell —
        # the per-decl flush makes the second pass see the row the first created.
        # Pins that dedup so a future flush refactor can't silently break it.
        db = db_session
        name = f"DupInteg-{uuid4().hex[:8]}"
        decl = {"integration_name": name, "template": {
            "name": name, "config_schema": [], "oauth": None}}
        created = await SolutionDeployer(db)._upsert_integration_shells([decl, decl])
        await db.flush()
        assert created == 1
        rows = (await db.execute(
            select(Integration).where(Integration.name == name)
        )).scalars().all()
        assert len(rows) == 1

    async def test_two_shells_same_provider_name_no_error(self, db_session) -> None:
        # Two DIFFERENT integrations whose OAuth providers share a provider_name.
        # Both shells are global (organization_id NULL), and the unique index
        # (organization_id, provider_name) treats NULLs as distinct in Postgres,
        # so this never collides — documents the design intent.
        db = db_session
        n1 = f"ShellA-{uuid4().hex[:8]}"
        n2 = f"ShellB-{uuid4().hex[:8]}"
        shared = "shared-provider"
        decls = [
            {"integration_name": nm, "template": {
                "name": nm, "config_schema": [],
                "oauth": {"provider_name": shared, "display_name": "S",
                          "oauth_flow_type": "authorization_code",
                          "authorization_url": "https://a", "token_url": "https://t",
                          "audience": None, "token_url_defaults": {},
                          "entity_id_source": None, "scopes": [], "redirect_uri": None}}}
            for nm in (n1, n2)
        ]
        created = await SolutionDeployer(db)._upsert_integration_shells(decls)
        await db.flush()
        assert created == 2
        providers = (await db.execute(
            select(OAuthProvider).where(OAuthProvider.provider_name == shared)
        )).scalars().all()
        assert len(providers) == 2

    async def test_connection_declarations_full_replace_removes_stale(
        self, db_session
    ) -> None:
        # _upsert_connection_declarations is deploy-owned FULL-REPLACE (unlike the
        # capture writer it mirrors, which only upserts). A re-deploy whose bundle
        # DROPS a connection must delete the now-stale SolutionConnectionSchema row.
        db = db_session
        dep = SolutionDeployer(db)
        slug = f"conn-decl-{uuid4().hex[:8]}"
        sol = Solution(id=uuid4(), slug=slug, name=slug.upper(), organization_id=None)
        db.add(sol)
        await db.flush()

        # First deploy: two declarations.
        await dep._upsert_connection_declarations(sol, [
            {"integration_name": "Keep", "position": 0,
             "template": {"name": "Keep", "config_schema": [], "oauth": None}},
            {"integration_name": "Drop", "position": 1,
             "template": {"name": "Drop", "config_schema": [], "oauth": None}},
        ])
        await db.flush()
        rows = (await db.execute(
            select(SolutionConnectionSchema).where(
                SolutionConnectionSchema.solution_id == sol.id
            )
        )).scalars().all()
        assert {r.integration_name for r in rows} == {"Keep", "Drop"}

        # Re-deploy with only "Keep" — "Drop" must be reconciled away.
        await dep._upsert_connection_declarations(sol, [
            {"integration_name": "Keep", "position": 0,
             "template": {
                 "name": "Keep",
                 "config_schema": [],
                 "oauth": {"scopes": ["profile.read", "calendar.read"]},
             }},
        ])
        await db.flush()
        rows = (await db.execute(
            select(SolutionConnectionSchema).where(
                SolutionConnectionSchema.solution_id == sol.id
            )
        )).scalars().all()
        assert {r.integration_name for r in rows} == {"Keep"}  # Drop reconciled away
        assert rows[0].template["oauth"]["scopes"] == [
            "profile.read",
            "calendar.read",
        ]

    async def test_connection_declarations_reconcile_under_guard(
        self, db_session
    ) -> None:
        # PRODUCTION-FAITHFUL: the read-only before_flush guard is installed at app
        # startup, so it is ALWAYS active. _upsert_connection_declarations must
        # UPDATE and DROP via Core statements (which bypass the ORM unit-of-work)
        # — an ORM `row.attr = ...` or `db.delete(row)` would land in
        # session.dirty/deleted and raise SolutionManagedWriteError (drive F5).
        from src.services.solutions.guard import install_solution_write_guard

        install_solution_write_guard()  # idempotent; mirrors app startup
        db = db_session
        dep = SolutionDeployer(db)
        slug = f"conn-decl-guard-{uuid4().hex[:8]}"
        sol = Solution(id=uuid4(), slug=slug, name=slug.upper(), organization_id=None)
        db.add(sol)
        await db.flush()

        # Deploy two declarations.
        await dep._upsert_connection_declarations(sol, [
            {"integration_name": "Keep", "position": 0,
             "template": {"name": "Keep", "config_schema": [], "oauth": None}},
            {"integration_name": "Drop", "position": 1,
             "template": {"name": "Drop", "config_schema": [], "oauth": None}},
        ])
        await db.flush()

        # Re-deploy: UPDATE Keep (new template/position) + DROP Drop — both must
        # succeed under the guard.
        await dep._upsert_connection_declarations(sol, [
            {"integration_name": "Keep", "position": 5,
             "template": {"name": "Keep", "config_schema": [], "oauth": None}},
        ])
        await db.flush()

        rows = (await db.execute(
            select(SolutionConnectionSchema).where(
                SolutionConnectionSchema.solution_id == sol.id
            )
        )).scalars().all()
        assert {r.integration_name for r in rows} == {"Keep"}
        assert rows[0].position == 5  # the UPDATE took effect (not just delete)

    async def test_no_oauth_template_creates_no_provider(self, db_session) -> None:
        db = db_session
        name = f"NoOAuth-{uuid4().hex[:8]}"
        created = await SolutionDeployer(db)._upsert_integration_shells(
            [{"integration_name": name, "template": {
                "name": name, "config_schema": [], "oauth": None}}]
        )
        await db.flush()
        assert created == 1
        integ = (await db.execute(
            select(Integration).where(Integration.name == name)
        )).scalar_one()
        provider = (await db.execute(
            select(OAuthProvider).where(OAuthProvider.integration_id == integ.id)
        )).scalar_one_or_none()
        assert provider is None
