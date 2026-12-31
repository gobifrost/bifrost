"""Unit tests for :mod:`bifrost.refs`.

Covers UUID pass-through, name lookup, ``path::func`` (workflow), slug (app),
ambiguity, and not-found paths across every supported kind.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import httpx
import pytest

from bifrost.refs import (
    AmbiguousRefError,
    RefNotFoundError,
    RefResolutionError,
    identity_label,
    resolve_ref,
)


# ---------------------------------------------------------------------------
# Fake HTTP client
# ---------------------------------------------------------------------------


class _FakeResponse:
    """Minimal stand-in for ``httpx.Response``."""

    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> Any:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", "http://test")
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=request,
                response=httpx.Response(self.status_code, request=request),
            )


class FakeClient:
    """Routes-to-payload map wrapped in an async ``get`` method."""

    def __init__(self, routes: dict[str, Any]) -> None:
        # Routes map exact request paths to either payloads or
        # (status_code, payload) tuples.
        self._routes = routes
        self.calls: list[str] = []
        self.params: list[Any] = []

    async def get(self, path: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(path)
        self.params.append(kwargs.get("params"))
        if path not in self._routes:
            return _FakeResponse(None, status_code=404)
        entry = self._routes[path]
        if isinstance(entry, tuple):
            status_code, payload = entry
            return _FakeResponse(payload, status_code=status_code)
        return _FakeResponse(entry)


# ---------------------------------------------------------------------------
# UUID pass-through
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_uuid_passthrough_skips_lookup() -> None:
    """A valid UUID short-circuits; no HTTP call is made."""
    client = FakeClient({})
    uid = str(uuid4())

    resolved = await resolve_ref(client, "workflow", uid)

    assert resolved == uid
    assert client.calls == []


# ---------------------------------------------------------------------------
# Per-kind name / UUID / ambiguity / not-found
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolve_org_by_name() -> None:
    org_id = str(uuid4())
    client = FakeClient({"/api/organizations": [{"id": org_id, "name": "Acme"}]})

    assert await resolve_ref(client, "org", "Acme") == org_id


@pytest.mark.asyncio
async def test_resolve_org_ambiguous_surfaces_candidates() -> None:
    id_a, id_b = str(uuid4()), str(uuid4())
    client = FakeClient(
        {
            "/api/organizations": [
                {"id": id_a, "name": "Acme"},
                {"id": id_b, "name": "Acme"},
            ]
        }
    )

    with pytest.raises(AmbiguousRefError) as excinfo:
        await resolve_ref(client, "org", "Acme")

    uuids = {c["uuid"] for c in excinfo.value.candidates}
    assert uuids == {id_a, id_b}
    assert excinfo.value.kind == "org"


@pytest.mark.asyncio
async def test_resolve_org_not_found() -> None:
    client = FakeClient({"/api/organizations": []})

    with pytest.raises(RefNotFoundError):
        await resolve_ref(client, "org", "Missing")


@pytest.mark.asyncio
async def test_resolve_role_by_name_uuid_ambiguous() -> None:
    role_id = str(uuid4())
    dup_a, dup_b = str(uuid4()), str(uuid4())

    client = FakeClient({"/api/roles": [{"id": role_id, "name": "Admin"}]})
    assert await resolve_ref(client, "role", "Admin") == role_id

    # UUID pass-through
    assert await resolve_ref(FakeClient({}), "role", role_id) == role_id

    # Ambiguous
    dup_client = FakeClient(
        {
            "/api/roles": [
                {"id": dup_a, "name": "Admin"},
                {"id": dup_b, "name": "Admin"},
            ]
        }
    )
    with pytest.raises(AmbiguousRefError):
        await resolve_ref(dup_client, "role", "Admin")


@pytest.mark.asyncio
async def test_role_lookup_includes_builtin_base_roles() -> None:
    role_id = str(uuid4())

    class BuiltinRoleClient:
        async def get(self, path: str, *, params: dict[str, bool]):
            assert path == "/api/roles"
            assert params == {"include_builtin": True}
            return _FakeResponse([{"id": role_id, "name": "User", "is_builtin": True}])

    assert await resolve_ref(BuiltinRoleClient(), "role", "User") == role_id


@pytest.mark.asyncio
async def test_resolve_workflow_by_path_func() -> None:
    wf_id = str(uuid4())
    client = FakeClient(
        {
            "/api/workflows": [
                {
                    "id": wf_id,
                    "name": "Billing Sync",
                    "function_name": "run_billing_sync",
                    "source_file_path": "/workspace/workflows/billing.py",
                    "relative_file_path": "/workspace/workflows/billing.py",
                    "organization_id": None,
                },
                {
                    "id": str(uuid4()),
                    "name": "Other",
                    "function_name": "other_fn",
                    "source_file_path": "/workspace/workflows/other.py",
                    "relative_file_path": "/workspace/workflows/other.py",
                },
            ]
        }
    )

    resolved = await resolve_ref(
        client, "workflow", "workflows/billing.py::run_billing_sync"
    )
    assert resolved == wf_id
    assert client.params == [{"function_name": "run_billing_sync"}]


@pytest.mark.asyncio
async def test_resolve_workflow_by_name_fallback() -> None:
    wf_id = str(uuid4())
    client = FakeClient(
        {
            "/api/workflows": [
                {
                    "id": wf_id,
                    "name": "Billing Sync",
                    "function_name": "run_billing_sync",
                    "source_file_path": "/workspace/workflows/billing.py",
                }
            ]
        }
    )

    assert await resolve_ref(client, "workflow", "Billing Sync") == wf_id
    assert client.params == [{"name": "Billing Sync"}]


@pytest.mark.asyncio
async def test_resolve_workflow_ignores_rows_an_older_server_did_not_filter() -> None:
    wf_id = str(uuid4())
    client = FakeClient(
        {
            "/api/workflows": [
                {"id": str(uuid4()), "name": "Other", "function_name": "other"},
                {"id": wf_id, "name": "Billing Sync", "function_name": "sync"},
            ]
        }
    )

    assert await resolve_ref(client, "workflow", "Billing Sync") == wf_id


@pytest.mark.asyncio
async def test_resolve_workflow_ambiguous_by_name() -> None:
    a, b = str(uuid4()), str(uuid4())
    client = FakeClient(
        {
            "/api/workflows": [
                {"id": a, "name": "Sync", "function_name": "f1"},
                {"id": b, "name": "Sync", "function_name": "f2"},
            ]
        }
    )

    with pytest.raises(AmbiguousRefError) as excinfo:
        await resolve_ref(client, "workflow", "Sync")
    assert len(excinfo.value.candidates) == 2


@pytest.mark.asyncio
async def test_resolve_workflow_not_found() -> None:
    client = FakeClient({"/api/workflows": []})
    with pytest.raises(RefNotFoundError):
        await resolve_ref(client, "workflow", "missing.py::missing_fn")


@pytest.mark.asyncio
async def test_resolve_form_by_name_uuid_and_ambiguous() -> None:
    form_id = str(uuid4())
    client = FakeClient(
        {"/api/forms": [{"id": form_id, "name": "Intake", "organization_id": None}]}
    )
    assert await resolve_ref(client, "form", "Intake") == form_id
    assert await resolve_ref(FakeClient({}), "form", form_id) == form_id

    a, b = str(uuid4()), str(uuid4())
    amb = FakeClient(
        {
            "/api/forms": [
                {"id": a, "name": "Intake", "organization_id": None},
                {"id": b, "name": "Intake", "organization_id": str(uuid4())},
            ]
        }
    )
    with pytest.raises(AmbiguousRefError):
        await resolve_ref(amb, "form", "Intake")


@pytest.mark.asyncio
async def test_resolve_agent_by_name_uuid_and_ambiguous() -> None:
    agent_id = str(uuid4())
    client = FakeClient(
        {"/api/agents": [{"id": agent_id, "name": "Triage", "organization_id": None}]}
    )
    assert await resolve_ref(client, "agent", "Triage") == agent_id
    assert await resolve_ref(FakeClient({}), "agent", agent_id) == agent_id

    a, b = str(uuid4()), str(uuid4())
    amb = FakeClient(
        {
            "/api/agents": [
                {"id": a, "name": "Triage", "organization_id": None},
                {"id": b, "name": "Triage", "organization_id": str(uuid4())},
            ]
        }
    )
    with pytest.raises(AmbiguousRefError):
        await resolve_ref(amb, "agent", "Triage")


@pytest.mark.asyncio
async def test_resolve_app_by_slug_direct_hit() -> None:
    app_id = str(uuid4())
    client = FakeClient(
        {
            "/api/applications/invoices": {
                "id": app_id,
                "slug": "invoices",
                "name": "Invoices",
                "organization_id": None,
            }
        }
    )
    assert await resolve_ref(client, "app", "invoices") == app_id


@pytest.mark.asyncio
async def test_resolve_app_by_name_fallback() -> None:
    app_id = str(uuid4())
    # A non-slug name goes straight to the exact list match.
    client = FakeClient(
        {
            "/api/applications": {
                "applications": [
                    {
                        "id": app_id,
                        "slug": "invoices",
                        "name": "Invoices App",
                        "organization_id": None,
                    }
                ],
                "total": 1,
            },
        }
    )
    assert await resolve_ref(client, "app", "Invoices App") == app_id
    assert client.calls == ["/api/applications"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    ["../../organizations", "東京", "sales%2F..%2Forganizations", "a" * 256],
)
async def test_resolve_app_name_never_becomes_a_path_segment(name: str) -> None:
    app_id = str(uuid4())
    client = FakeClient(
        {
            "/api/applications": {
                "applications": [
                    {
                        "id": app_id,
                        "slug": "safe-app",
                        "name": name,
                        "organization_id": None,
                    }
                ],
                "total": 1,
            }
        }
    )

    assert await resolve_ref(client, "app", name) == app_id
    assert client.calls == ["/api/applications"]


@pytest.mark.asyncio
async def test_resolve_app_canonical_name_falls_back_after_slug_not_found() -> None:
    app_id = str(uuid4())
    client = FakeClient(
        {
            "/api/applications/invoices": (404, {"detail": "not found"}),
            "/api/applications": {
                "applications": [
                    {
                        "id": app_id,
                        "slug": "invoices-app",
                        "name": "invoices",
                        "organization_id": None,
                    }
                ],
                "total": 1,
            },
        }
    )

    assert await resolve_ref(client, "app", "invoices") == app_id
    assert client.calls == ["/api/applications/invoices", "/api/applications"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"id": str(uuid4())}, id="missing-slug"),
        pytest.param({"id": str(uuid4()), "slug": "other-app"}, id="wrong-slug"),
        pytest.param({"id": "not-a-uuid", "slug": "invoices"}, id="non-uuid-id"),
        pytest.param([], id="non-object"),
    ],
)
async def test_resolve_app_rejects_malformed_direct_response(payload: Any) -> None:
    client = FakeClient({"/api/applications/invoices": payload})

    with pytest.raises(RefResolutionError, match="Invalid application response"):
        await resolve_ref(client, "app", "invoices")


@pytest.mark.asyncio
async def test_resolve_app_propagates_direct_slug_errors() -> None:
    client = FakeClient({"/api/applications/invoices": (500, {"detail": "failure"})})

    with pytest.raises(httpx.HTTPStatusError):
        await resolve_ref(client, "app", "invoices")


@pytest.mark.asyncio
async def test_resolve_app_ambiguous_by_name() -> None:
    a, b = str(uuid4()), str(uuid4())
    client = FakeClient(
        {
            "/api/applications/Invoices": (404, None),
            "/api/applications": {
                "applications": [
                    {"id": a, "slug": "invoices-1", "name": "Invoices", "organization_id": None},
                    {"id": b, "slug": "invoices-2", "name": "Invoices", "organization_id": str(uuid4())},
                ],
                "total": 2,
            },
        }
    )
    with pytest.raises(AmbiguousRefError):
        await resolve_ref(client, "app", "Invoices")


@pytest.mark.asyncio
async def test_resolve_app_not_found() -> None:
    client = FakeClient(
        {
            "/api/applications/nope": (404, None),
            "/api/applications": {"applications": [], "total": 0},
        }
    )
    with pytest.raises(RefNotFoundError):
        await resolve_ref(client, "app", "nope")


@pytest.mark.asyncio
async def test_resolve_integration_by_name_uuid_and_ambiguous() -> None:
    int_id = str(uuid4())
    client = FakeClient(
        {"/api/integrations": {"items": [{"id": int_id, "name": "Pax8"}], "total": 1}}
    )
    assert await resolve_ref(client, "integration", "Pax8") == int_id
    assert await resolve_ref(FakeClient({}), "integration", int_id) == int_id

    a, b = str(uuid4()), str(uuid4())
    amb = FakeClient(
        {
            "/api/integrations": {
                "items": [
                    {"id": a, "name": "Pax8"},
                    {"id": b, "name": "Pax8"},
                ],
                "total": 2,
            }
        }
    )
    with pytest.raises(AmbiguousRefError):
        await resolve_ref(amb, "integration", "Pax8")


@pytest.mark.asyncio
async def test_resolve_table_by_name_uuid_and_ambiguous() -> None:
    table_id = str(uuid4())
    client = FakeClient(
        {
            "/api/tables": {
                "tables": [
                    {"id": table_id, "name": "tickets", "organization_id": None}
                ],
                "total": 1,
            }
        }
    )
    assert await resolve_ref(client, "table", "tickets") == table_id
    assert await resolve_ref(FakeClient({}), "table", table_id) == table_id

    a, b = str(uuid4()), str(uuid4())
    amb = FakeClient(
        {
            "/api/tables": {
                "tables": [
                    {"id": a, "name": "tickets", "organization_id": None},
                    {"id": b, "name": "tickets", "organization_id": str(uuid4())},
                ],
                "total": 2,
            }
        }
    )
    with pytest.raises(AmbiguousRefError):
        await resolve_ref(amb, "table", "tickets")


@pytest.mark.asyncio
async def test_resolve_event_source_by_name_uuid_and_ambiguous() -> None:
    es_id = str(uuid4())
    client = FakeClient(
        {
            "/api/events/sources": {
                "items": [{"id": es_id, "name": "nightly-sync", "organization_id": None}],
                "total": 1,
            }
        }
    )
    assert await resolve_ref(client, "event_source", "nightly-sync") == es_id
    assert await resolve_ref(FakeClient({}), "event_source", es_id) == es_id

    a, b = str(uuid4()), str(uuid4())
    amb = FakeClient(
        {
            "/api/events/sources": {
                "items": [
                    {"id": a, "name": "nightly-sync", "organization_id": None},
                    {"id": b, "name": "nightly-sync", "organization_id": str(uuid4())},
                ],
                "total": 2,
            }
        }
    )
    with pytest.raises(AmbiguousRefError):
        await resolve_ref(amb, "event_source", "nightly-sync")


@pytest.mark.asyncio
async def test_resolve_config_by_key_uuid_and_ambiguous() -> None:
    cfg_id = str(uuid4())
    client = FakeClient(
        {
            "/api/config": [
                {"id": cfg_id, "key": "feature_flag", "value": "on", "org_id": None}
            ]
        }
    )
    assert await resolve_ref(client, "config", "feature_flag") == cfg_id
    assert await resolve_ref(FakeClient({}), "config", cfg_id) == cfg_id

    a, b = str(uuid4()), str(uuid4())
    amb = FakeClient(
        {
            "/api/config": [
                {"id": a, "key": "feature_flag", "value": "on", "org_id": None},
                {
                    "id": b,
                    "key": "feature_flag",
                    "value": "off",
                    "org_id": str(uuid4()),
                },
            ]
        }
    )
    with pytest.raises(AmbiguousRefError):
        await resolve_ref(amb, "config", "feature_flag")


# ---------------------------------------------------------------------------
# User refs (email)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolve_user_by_email_matches_exactly_ignoring_case() -> None:
    uid = uuid4()
    client = FakeClient(
        {
            "/api/users": [
                {"id": str(uid), "email": "Ada@Contoso.test", "organization_id": None},
                {"id": str(uuid4()), "email": "ada@contoso.test.au", "organization_id": None},
            ]
        }
    )
    assert await resolve_ref(client, "user", "ada@contoso.test") == str(uid)


@pytest.mark.asyncio
async def test_resolve_user_not_found() -> None:
    client = FakeClient(
        {
            "/api/users": [{"id": str(uuid4()), "email": "other@contoso.test", "organization_id": None}],
            "/api/identities": [_identity(uuid4(), "Default Identity", "org_default")],
        }
    )
    with pytest.raises(RefNotFoundError):
        await resolve_ref(client, "user", "ada@contoso.test")


@pytest.mark.asyncio
async def test_a_user_matched_by_email_looks_up_no_identity() -> None:
    uid = uuid4()
    client = FakeClient({"/api/users": [{"id": str(uid), "email": "ada@contoso.test", "organization_id": None}]})

    assert await resolve_ref(client, "user", "ada@contoso.test") == str(uid)
    assert client.calls == ["/api/users"]


@pytest.mark.asyncio
async def test_a_user_ref_no_person_matches_resolves_an_identity() -> None:
    """``users access`` and ``users roles`` take an identity the way ``--run-as`` does."""
    contoso, nightly = uuid4(), uuid4()
    client = FakeClient(
        {
            "/api/users": [],
            "/api/identities": [
                _identity(contoso, "Default Identity", "org_default"),
                _identity(uuid4(), "Default Identity", "org_default", organization="Fabrikam"),
                _identity(nightly, "Contoso Nightly"),
            ],
        }
    )

    assert await resolve_ref(client, "user", "Default Identity (Contoso)") == str(contoso)
    assert await resolve_ref(client, "user", "contoso nightly") == str(nightly)
    with pytest.raises(AmbiguousRefError):
        await resolve_ref(client, "user", "Default Identity")


@pytest.mark.asyncio
async def test_resolve_user_ambiguous_surfaces_candidates() -> None:
    first, second = uuid4(), uuid4()
    client = FakeClient(
        {
            "/api/users": [
                {"id": str(first), "email": "ada@contoso.test", "organization_id": None},
                {"id": str(second), "email": "ADA@contoso.test", "organization_id": None},
            ]
        }
    )
    with pytest.raises(AmbiguousRefError) as exc_info:
        await resolve_ref(client, "user", "ada@contoso.test")
    assert {c["uuid"] for c in exc_info.value.candidates} == {str(first), str(second)}


# ---------------------------------------------------------------------------
# Identity refs (name)
# ---------------------------------------------------------------------------


def _identity(identity_id: Any, name: str, kind: str = "custom", organization: str | None = "Contoso") -> dict:
    """An identity as ``GET /api/identities`` returns it, as far as the resolver reads it."""
    return {
        "id": str(identity_id),
        "name": name,
        "identity_kind": kind,
        "organization_id": str(uuid4()) if organization else None,
        "organization_name": organization,
    }


@pytest.mark.asyncio
async def test_resolve_identity_by_name_matches_exactly_ignoring_case() -> None:
    uid = uuid4()
    client = FakeClient(
        {
            "/api/identities": [
                _identity(uid, "Contoso Nightly"),
                _identity(uuid4(), "Contoso Nightly Backup", organization=None),
            ]
        }
    )
    assert await resolve_ref(client, "identity", "contoso nightly") == str(uid)


@pytest.mark.asyncio
async def test_resolve_identity_uuid_passes_through_without_a_lookup() -> None:
    uid = uuid4()
    client = FakeClient({})
    assert await resolve_ref(client, "identity", str(uid)) == str(uid)
    assert client.calls == []


@pytest.mark.asyncio
async def test_resolve_identity_not_found() -> None:
    client = FakeClient({"/api/identities": [_identity(uuid4(), "Other", organization=None)]})
    with pytest.raises(RefNotFoundError):
        await resolve_ref(client, "identity", "Contoso Nightly")


@pytest.mark.asyncio
async def test_a_custom_name_repeated_across_organizations_is_ambiguous() -> None:
    first, second = uuid4(), uuid4()
    client = FakeClient(
        {
            "/api/identities": [
                _identity(first, "Nightly"),
                _identity(second, "NIGHTLY", organization=None),
            ]
        }
    )
    with pytest.raises(AmbiguousRefError) as exc_info:
        await resolve_ref(client, "identity", "nightly")
    assert {(c["name"], c["uuid"]) for c in exc_info.value.candidates} == {
        ("Nightly (Contoso)", str(first)),
        ("NIGHTLY (Global)", str(second)),
    }


@pytest.mark.asyncio
async def test_default_identity_by_name_is_ambiguous_and_candidates_carry_their_place() -> None:
    contoso, fabrikam, shared = uuid4(), uuid4(), uuid4()
    client = FakeClient(
        {
            "/api/identities": [
                _identity(shared, "Default Identity", "global_default", organization=None),
                _identity(contoso, "Default Identity", "org_default"),
                _identity(fabrikam, "Default Identity", "org_default", organization="Fabrikam"),
            ]
        }
    )
    with pytest.raises(AmbiguousRefError) as exc_info:
        await resolve_ref(client, "identity", "Default Identity")
    assert {(c["name"], c["uuid"]) for c in exc_info.value.candidates} == {
        ("Default Identity (Global)", str(shared)),
        ("Default Identity (Contoso)", str(contoso)),
        ("Default Identity (Fabrikam)", str(fabrikam)),
    }


@pytest.mark.asyncio
async def test_an_identity_is_named_by_its_label_too() -> None:
    """The label the CLI prints names one identity: ``Default Identity (Contoso)``."""
    contoso, shared = uuid4(), uuid4()
    client = FakeClient(
        {
            "/api/identities": [
                _identity(shared, "Default Identity", "global_default", organization=None),
                _identity(contoso, "Default Identity", "org_default"),
                _identity(uuid4(), "Default Identity", "org_default", organization="Fabrikam"),
            ]
        }
    )

    assert await resolve_ref(client, "identity", "default identity (contoso)") == str(contoso)
    assert await resolve_ref(client, "identity", "Default Identity (Global)") == str(shared)


@pytest.mark.parametrize(
    ("identity", "label"),
    [
        (_identity(uuid4(), "Default Identity", "org_default"), "Default Identity (Contoso)"),
        (_identity(uuid4(), "Default Identity", "global_default", organization=None), "Default Identity (Global)"),
        (_identity(uuid4(), "Contoso Nightly"), "Contoso Nightly (Contoso)"),
    ],
)
def test_identity_label_gives_every_identity_its_place(identity: dict, label: str) -> None:
    assert identity_label(identity) == label


# ---------------------------------------------------------------------------
# Cache behavior
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cache_reuses_prior_resolution() -> None:
    """Second resolve with the same cache must not re-hit the network."""
    role_id = str(uuid4())
    client = FakeClient({"/api/roles": [{"id": role_id, "name": "Admin"}]})
    cache: dict[tuple[str, str], str] = {}

    first = await resolve_ref(client, "role", "Admin", cache=cache)
    call_count_after_first = len(client.calls)
    second = await resolve_ref(client, "role", "Admin", cache=cache)

    assert first == second == role_id
    assert call_count_after_first == 1
    assert len(client.calls) == 1  # cache hit — no second call


@pytest.mark.asyncio
async def test_unknown_kind_raises_value_error() -> None:
    with pytest.raises(ValueError, match="Unknown ref kind"):
        await resolve_ref(FakeClient({}), "bogus", "x")  # type: ignore[arg-type]
