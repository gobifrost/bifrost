"""Worker-local, execution-bound calls to explicitly published Solution functions."""

from __future__ import annotations

import hmac
import secrets
import time
from hashlib import sha256
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import select

from src.config import get_settings
from src.core.cache import get_redis
from src.core.database import get_db_context
from src.core.request_actor import actor_from_runtime_principal
from src.models.orm.organizations import Organization
from src.models.orm.solutions import Solution
from src.services.authorization.enforce import (
    allows_permission,
    load_caller,
    user_reach,
)
from src.services.authorization.runtime_auth import load_runtime_principal
from src.services.audit import emit_audit


class Invocation(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    module_name: str | None = None
    slug: str | None = None
    installation_id: UUID | None = None
    module: str
    function: str


class Grant(BaseModel):
    execution_id: UUID
    target: UUID
    generation: str
    chain: tuple[UUID, ...]
    module: str
    function: str


def _key(token: str) -> str:
    return "solution-call:" + sha256(token.encode()).hexdigest()


def _grant_mac(key: str, payload: str) -> str:
    # Authenticate the cache entry and its exact lookup key independently of Redis.
    return hmac.digest(
        get_settings().secret_key.encode(), f"{key}:{payload}".encode(), "sha256"
    ).hex()


def _sign_grant(key: str, grant: Grant, ttl: int) -> str:
    payload = f"{int(time.time()) + ttl}:{grant.model_dump_json()}"
    return f"{_grant_mac(key, payload)}:{payload}"


async def _get_grant(token: str) -> Grant | None:
    key = _key(token)
    async with get_redis() as redis:
        raw = await redis.get(key)
    if not raw:
        return None
    signature, _, payload = raw.partition(":")
    if not hmac.compare_digest(signature.encode(), _grant_mac(key, payload).encode()):
        return None
    expires, _, data = payload.partition(":")
    if int(expires) <= time.time():
        return None
    return Grant.model_validate_json(data)


async def authenticate_export(db, token: str):
    """Recheck the durable caller and installation on every SDK request."""
    grant = await _get_grant(token)
    if not grant:
        return None
    principal = await load_runtime_principal(
        db, {"credential_kind": "workflow_execution", "sub": str(grant.execution_id)}
    )
    target = await db.get(Solution, grant.target)
    if (
        principal is None
        or principal.runtime_authority is None
        or target is None
        or target.status != "active"
        or not target.allow_sdk_access
        or target.updated_at.isoformat() != grant.generation
    ):
        return None
    caller = await load_caller(db, principal)
    if not user_reach(caller).covers(target.organization_id):
        return None
    runtime = replace(
        principal.runtime_authority,
        solution_id=target.id,
        solution_active=True,
        sdk_source_hashes=target.sdk_source_hashes,
    )
    return replace(
        principal, runtime_authority=runtime, engine_solution_id=str(target.id)
    )


async def resolve_export(db, user, call: Invocation):
    runtime = user.runtime_authority
    if (
        runtime is None
        or runtime.kind != "workflow_execution"
        or runtime.solution_active is False
    ):
        raise HTTPException(403, "A live workflow is required")
    caller = await load_caller(db, user)
    org = runtime.organization_id
    if not allows_permission(caller, "workflows.execute", org):
        raise HTTPException(403, "Workflow execution is required")
    if bool(call.slug) == bool(call.module_name):
        raise HTTPException(422, "Select one Solution")
    selector = (
        Solution.slug == call.slug
        if call.slug
        else Solution.module_name == call.module_name
    )
    stmt = select(Solution).where(selector)
    if call.installation_id:
        stmt = stmt.where(Solution.id == call.installation_id)
    else:
        stmt = stmt.where(
            (Solution.organization_id == org) | Solution.organization_id.is_(None)
        )
    rows = (await db.scalars(stmt)).all()
    preferred = [row for row in rows if row.organization_id == org] or rows
    missing = HTTPException(404, "Solution export unavailable")
    if len(preferred) != 1:
        raise missing
    target = preferred[0]
    if (
        target.status != "active"
        or not target.allow_sdk_access
        or not user_reach(caller).covers(target.organization_id)
    ):
        raise missing
    entry = target.sdk_exports.get(call.module, {}).get(call.function)
    if not entry or entry["path"] not in target.sdk_source_hashes:
        raise missing
    return target, entry


async def handle_call_event(info, event):
    """The owning bridge has fenced the launcher and matched its live workflow."""
    try:
        async with get_db_context() as db:
            eid = str(info.execution_id)
            if event["action"] == "finish":
                return await _finish(db, eid, event)
            if event["action"] != "authorize":
                raise HTTPException(400, "Invalid Solution action")
            call = Invocation.model_validate(event["selector"])
            previous = None
            if parent := event.get("parent_grant"):
                previous = await _get_grant(parent)
                if previous is None or str(previous.execution_id) != eid:
                    raise HTTPException(403, "Invalid parent call")
                user = await authenticate_export(db, parent)
            else:
                user = await load_runtime_principal(
                    db, {"credential_kind": "workflow_execution", "sub": eid}
                )
            if not user:
                raise HTTPException(403, "Parent execution ended")
            return await _authorize(db, user, info, call, previous)
    except ValidationError:
        return {"success": False, "error": "Invalid Solution call"}
    except HTTPException as exc:
        return {"success": False, "error": exc.detail}


async def _authorize(db, user, info, call, previous):
    target, entry = await resolve_export(db, user, call)
    runtime = user.runtime_authority
    chain = (
        previous.chain
        if previous
        else ((runtime.solution_id,) if runtime.solution_id else ())
    )
    if target.id in chain or len(chain) >= 8:
        raise HTTPException(409, "Recursive Solution call")
    generation = target.updated_at.isoformat()
    selector = (call.module_name, call.slug, call.installation_id)
    binding = (target.id, generation)
    if (
        info.sdk_bindings.setdefault(selector, binding) != binding
        or info.sdk_bindings.setdefault((target.id,), binding) != binding
    ):
        raise HTTPException(409, "Solution changed during execution")
    organization = (
        await db.get(Organization, runtime.organization_id)
        if runtime.organization_id
        else None
    )
    deadline = (
        info.started_at + timedelta(seconds=info.timeout_seconds)
        if info.timeout_seconds
        else None
    )
    grant = Grant(
        execution_id=runtime.credential_id,
        target=target.id,
        generation=generation,
        chain=(*chain, target.id),
        module=call.module,
        function=call.function,
    )
    context = {
        "sdk_export": True,
        "engine_token": "bf_sdk_" + secrets.token_urlsafe(48),
        "solution_id": str(target.id),
        "outbound": target.allow_outbound_access,
        "source_hashes": target.sdk_source_hashes,
        "path": entry["path"],
        "function": call.function,
        "identity": {
            "user_id": str(user.user_id),
            "name": user.name,
            "email": user.email,
            "is_platform_admin": user.is_superuser,
            "is_function_key": False,
            "original_user_id": str(runtime.run_user.user_id),
            "original_user_is_platform_admin": runtime.run_user.is_platform_admin,
            "scope": str(organization.id) if organization else "GLOBAL",
            "workflow_deadline": deadline.isoformat() if deadline else None,
            "workflow_timeout_seconds": info.timeout_seconds,
            "organization": None
            if organization is None
            else {
                "id": str(organization.id),
                "name": organization.name,
                "is_provider": organization.is_provider,
            },
        },
    }
    ttl = (
        max(1, int(info.timeout_seconds - info.elapsed_seconds) + 1)
        if deadline
        else 3600
    )
    async with get_redis() as redis:
        key = _key(context["engine_token"])
        await redis.set(key, _sign_grant(key, grant, ttl), ex=ttl)
    return {"success": True, "context": context}


async def _finish(db, eid, event):
    token = event["token"]
    grant = await _get_grant(token)
    if grant is None or str(grant.execution_id) != eid:
        return {"success": False, "error": "Expired Solution call"}
    async with get_redis() as redis:
        await redis.delete(_key(token))
    principal = await load_runtime_principal(
        db, {"credential_kind": "workflow_execution", "sub": eid}
    )
    if not principal or not principal.runtime_authority:
        return {"success": False, "error": "Parent execution ended"}
    await emit_audit(
        db,
        "solution.invoke",
        resource_type="solution",
        resource_id=grant.target,
        actor_override=actor_from_runtime_principal(
            principal, ip_address=None, user_agent=None
        ),
        outcome="success" if event["outcome"] == "success" else "failure",
        details={
            "execution_id": eid,
            "original_user_id": str(principal.runtime_authority.run_user.user_id),
            "source_solution_id": str(grant.chain[-2])
            if len(grant.chain) > 1
            else None,
            "generation": grant.generation,
            "module": grant.module,
            "function": grant.function,
            "duration_ms": event["duration_ms"],
        },
    )
    return {"success": True}
