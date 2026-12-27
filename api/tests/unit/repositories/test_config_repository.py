"""ConfigRepository.list_configs: the rows a scoped list returns and their shape."""

from uuid import uuid4

import pytest

from src.core.org_filter import OrgFilterType
from src.core.security import SECRET_PLACEHOLDER
from src.models.enums import ConfigType
from src.models.orm.config import Config
from src.models.orm.integrations import Integration
from src.models.orm.organizations import Organization
from src.repositories.config import ConfigRepository

pytestmark = pytest.mark.e2e


async def test_list_configs_returns_scoped_rows_with_secrets_masked(db_session):
    org, other_org = (
        Organization(id=uuid4(), name=f"Org-{uuid4().hex[:6]}", created_by="op@test")
        for _ in range(2)
    )
    integration = Integration(id=uuid4(), name=f"Integration-{uuid4().hex[:6]}")
    db_session.add_all([org, other_org, integration])
    await db_session.flush()

    prefix = uuid4().hex[:8]

    def config(name, organization_id, value, config_type=ConfigType.STRING, integration_id=None):
        return Config(
            key=f"{prefix}-{name}",
            organization_id=organization_id,
            integration_id=integration_id,
            value={"value": value},
            config_type=config_type,
            updated_by="op@test",
        )

    db_session.add_all([
        config("a-global", None, "shared"),
        config("b-secret", org.id, "ciphertext", ConfigType.SECRET),
        config("c-integration", org.id, 5, ConfigType.INT, integration.id),
        config("d-other-org", other_org.id, "foreign"),
    ])
    await db_session.flush()

    async def listed(filter_type):
        rows = await ConfigRepository(db_session, org_id=org.id).list_configs(filter_type)
        return [
            (row.key.removeprefix(f"{prefix}-"), row.value, row.type.value, row.scope, row.org_id, row.integration_name)
            for row in rows
            if row.key.startswith(prefix)
        ]

    global_row = ("a-global", "shared", "string", "GLOBAL", None, None)
    assert await listed(OrgFilterType.GLOBAL_ONLY) == [global_row]
    assert await listed(OrgFilterType.ORG_PLUS_GLOBAL) == [
        global_row,
        ("b-secret", SECRET_PLACEHOLDER, "secret", "org", str(org.id), None),
        ("c-integration", 5, "int", "org", str(org.id), integration.name),
    ]
