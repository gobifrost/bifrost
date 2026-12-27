"""CRUD endpoints for app embed secrets."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, status
from sqlalchemy import select

from src.core.auth import Context, CurrentUser
from src.models.contracts.applications import (
    EmbedSecretCreate,
    EmbedSecretCreatedResponse,
    EmbedSecretResponse,
    EmbedSecretUpdate,
)
from src.models.orm.app_embed_secrets import AppEmbedSecret
from src.models.orm.applications import Application
from src.routers.applications import get_application_by_id_or_404
from src.services.authorization.enforce import load_caller, require_named_permission
from src.services.embed_secrets import (
    change_embed_secret,
    describe_embed_secret,
    store_embed_secret,
)

router = APIRouter(
    prefix="/api/applications/{app_id}/embed-secrets",
    tags=["App Embed Secrets"],
)


async def _get_app_or_404(ctx: Context, app_id: UUID) -> Application:
    """Resolve the App with its ordinary sharing and original-user reach."""
    return await get_application_by_id_or_404(ctx, app_id)


async def _require_embed_secret_permission(
    ctx: Context, app_id: UUID, permission: str
) -> Application:
    app = await _get_app_or_404(ctx, app_id)
    caller = await load_caller(ctx.db, ctx.user)
    require_named_permission(caller, permission, app.organization_id)
    return app


async def _get_embed_secret_or_404(ctx: Context, app_id: UUID, secret_id: UUID) -> AppEmbedSecret:
    result = await ctx.db.execute(
        select(AppEmbedSecret).where(
            AppEmbedSecret.id == secret_id,
            AppEmbedSecret.application_id == app_id,
        )
    )
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="Embed secret not found")
    return record


@router.post(
    "",
    response_model=EmbedSecretCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an embed secret for an app",
)
async def create_embed_secret(
    body: EmbedSecretCreate,
    ctx: Context,
    current_user: CurrentUser,
    app_id: UUID = Path(...),
):
    await _require_embed_secret_permission(ctx, app_id, "settings.readwrite")
    await _require_embed_secret_permission(ctx, app_id, "secrets.read")

    record = AppEmbedSecret(application_id=app_id, created_by=current_user.user_id)
    return await store_embed_secret(ctx.db, record, body)


@router.get(
    "",
    response_model=list[EmbedSecretResponse],
    summary="List embed secrets for an app",
)
async def list_embed_secrets(
    ctx: Context,
    _user: CurrentUser,
    app_id: UUID = Path(...),
):
    await _require_embed_secret_permission(ctx, app_id, "secrets.read")

    result = await ctx.db.execute(
        select(AppEmbedSecret)
        .where(AppEmbedSecret.application_id == app_id)
        .order_by(AppEmbedSecret.created_at.desc())
    )
    records = result.scalars().all()

    return [describe_embed_secret(r) for r in records]


@router.patch(
    "/{secret_id}",
    response_model=EmbedSecretResponse,
    summary="Update an embed secret",
)
async def update_embed_secret(
    body: EmbedSecretUpdate,
    ctx: Context,
    _user: CurrentUser,
    app_id: UUID = Path(...),
    secret_id: UUID = Path(...),
):
    await _require_embed_secret_permission(ctx, app_id, "settings.readwrite")
    record = await _get_embed_secret_or_404(ctx, app_id, secret_id)
    return await change_embed_secret(ctx.db, record, body)


@router.delete(
    "/{secret_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an embed secret",
)
async def delete_embed_secret(
    ctx: Context,
    _user: CurrentUser,
    app_id: UUID = Path(...),
    secret_id: UUID = Path(...),
):
    await _require_embed_secret_permission(ctx, app_id, "settings.readwrite")
    record = await _get_embed_secret_or_404(ctx, app_id, secret_id)
    await ctx.db.delete(record)
    await ctx.db.commit()
