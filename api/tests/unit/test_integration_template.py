from src.services.solutions.integration_template import (
    _SAFE_OAUTH_FIELDS,
    build_integration_template,
)


class _Prov:
    provider_name = "halo"
    display_name = "HaloPSA"
    oauth_flow_type = "authorization_code"
    authorization_url = "https://auth"
    token_url = "https://token"
    audience = None
    token_url_defaults = {}
    entity_id_source = None
    scopes = ["all"]
    redirect_uri = None
    client_id = "SECRET-CLIENT"
    encrypted_client_secret = b"SECRET"
    provider_metadata = {"tenant_id": "environment-tenant"}


class _Schema:
    key = "url"
    type = "string"
    required = True
    description = None
    options = None
    option_labels = None
    position = 0


class _Integration:
    name = "HaloPSA"
    entity_id_name = "tenant"
    default_entity_id = "source-tenant"
    list_entities_data_provider_id = "4d227f07-94a2-4f3d-bd82-1656934a3e3b"
    connection_fields = [{
        "key": "tenant", "label": "Tenant", "managed": False,
        "source_integration": None,
    }]
    allow_personal_connections = True
    config_schema = [_Schema()]
    oauth_provider = _Prov()


def test_template_carries_safe_fields_and_scrubs_secrets():
    t = build_integration_template(_Integration())
    assert t["name"] == "HaloPSA"
    assert t["config_schema"][0]["key"] == "url"
    assert t["oauth"]["authorization_url"] == "https://auth"
    assert t["oauth"]["scopes"] == ["all"]
    # Pin the allowlist contract directly so a stray field addition is caught.
    assert set(t["oauth"].keys()) == set(_SAFE_OAUTH_FIELDS)
    # No secret survives anywhere in the serialized template.
    blob = repr(t)
    assert "SECRET-CLIENT" not in blob and "SECRET" not in blob
    assert "client_id" not in t["oauth"]
    assert "client_secret" not in t["oauth"]
    assert "redirect_uri" not in t["oauth"]
    assert "token_url_defaults" not in t["oauth"]
    assert "tenant_id" not in t["oauth"]
    assert "environment-tenant" not in blob
    assert "default_entity_id" not in t
    assert "data_provider_id" not in t
    assert "source-tenant" not in blob
    assert t["connection_fields"] == _Integration.connection_fields
    assert t["allow_personal_connections"] is True


def test_template_no_oauth_when_provider_absent():
    class _NoOauth:
        name = "ApiKeyInteg"
        entity_id_name = None
        default_entity_id = None
        list_entities_data_provider_id = None
        config_schema = []
        oauth_provider = None
    t = build_integration_template(_NoOauth())
    assert t["oauth"] is None
    assert t["name"] == "ApiKeyInteg"


def test_template_carries_static_choices_without_connection_credentials():
    class _Choices(_Schema):
        key = "region"
        options = ["us", "eu", "apac"]
        option_labels = {"us": "United States", "eu": "Europe"}

    class _WithChoices(_Integration):
        config_schema = [_Choices()]

    template = build_integration_template(_WithChoices())
    assert template["config_schema"][0]["options"] == ["us", "eu", "apac"]
    assert template["config_schema"][0]["option_labels"] == {"us": "United States", "eu": "Europe"}
    assert "client_id" not in template["oauth"]


def test_template_preserves_workflow_shortcuts():
    from uuid import uuid4

    class LinkedIntegration(_Integration):
        workflow_links = [{"workflow_id": str(uuid4()), "label": "Sync Now", "pinned": True}]

    assert build_integration_template(LinkedIntegration())["workflow_links"] == LinkedIntegration.workflow_links
