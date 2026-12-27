"""CRUD endpoints for form embed secrets."""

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
from src.models.orm.form_embed_secrets import FormEmbedSecret
from src.models.orm.forms import Form
from shared.sdk_forms import check_form_access
from src.services.authorization.enforce import load_caller, require_permission, user_reach
from src.services.embed_secrets import (
    change_embed_secret,
    describe_embed_secret,
    store_embed_secret,
)

router = APIRouter(
    prefix="/api/forms/{form_id}/embed-secrets",
    tags=["Form Embed Secrets"],
)


async def _get_form_or_404(ctx: Context, form_id: UUID) -> Form:
    result = await ctx.db.execute(select(Form).where(Form.id == form_id))
    form = result.scalar_one_or_none()
    if not form:
        raise HTTPException(status_code=404, detail="Form not found")
    return form


async def _require_embed_secret_permission(
    ctx: Context, user: CurrentUser, form_id: UUID, permission: str
) -> Form:
    """Apply normal Form sharing plus a named permission at the actual row."""
    form = await _get_form_or_404(ctx, form_id)
    caller = await load_caller(ctx.db, user)
    if not user_reach(caller).covers(form.organization_id):
        raise HTTPException(status_code=404, detail="Form not found")
    if not await check_form_access(ctx.db, form, caller):
        raise HTTPException(status_code=403, detail="Access denied to form")
    require_permission(caller, permission, form.organization_id)
    return form


async def _get_embed_secret_or_404(ctx: Context, form_id: UUID, secret_id: UUID) -> FormEmbedSecret:
    result = await ctx.db.execute(
        select(FormEmbedSecret).where(
            FormEmbedSecret.id == secret_id,
            FormEmbedSecret.form_id == form_id,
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
    summary="Create an embed secret for a form",
)
async def create_form_embed_secret(
    body: EmbedSecretCreate,
    ctx: Context,
    current_user: CurrentUser,
    form_id: UUID = Path(...),
):
    await _require_embed_secret_permission(ctx, current_user, form_id, "settings.readwrite")
    await _require_embed_secret_permission(ctx, current_user, form_id, "secrets.read")

    record = FormEmbedSecret(form_id=form_id, created_by=current_user.user_id)
    return await store_embed_secret(ctx.db, record, body)


@router.get(
    "",
    response_model=list[EmbedSecretResponse],
    summary="List embed secrets for a form",
)
async def list_form_embed_secrets(
    ctx: Context,
    _user: CurrentUser,
    form_id: UUID = Path(...),
):
    # This response deliberately excludes raw secret material.  It is form
    # configuration metadata, so keep its gate aligned with the other HMAC
    # settings operations.  Creating a secret remains separately gated by
    # ``secrets.read`` because it returns the raw value once.
    await _require_embed_secret_permission(ctx, _user, form_id, "settings.readwrite")

    result = await ctx.db.execute(
        select(FormEmbedSecret)
        .where(FormEmbedSecret.form_id == form_id)
        .order_by(FormEmbedSecret.created_at.desc())
    )
    records = result.scalars().all()

    return [describe_embed_secret(r) for r in records]


@router.patch(
    "/{secret_id}",
    response_model=EmbedSecretResponse,
    summary="Update a form embed secret",
)
async def update_form_embed_secret(
    body: EmbedSecretUpdate,
    ctx: Context,
    _user: CurrentUser,
    form_id: UUID = Path(...),
    secret_id: UUID = Path(...),
):
    await _require_embed_secret_permission(ctx, _user, form_id, "settings.readwrite")
    record = await _get_embed_secret_or_404(ctx, form_id, secret_id)
    return await change_embed_secret(ctx.db, record, body)


@router.delete(
    "/{secret_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a form embed secret",
)
async def delete_form_embed_secret(
    ctx: Context,
    _user: CurrentUser,
    form_id: UUID = Path(...),
    secret_id: UUID = Path(...),
):
    await _require_embed_secret_permission(ctx, _user, form_id, "settings.readwrite")
    record = await _get_embed_secret_or_404(ctx, form_id, secret_id)
    await ctx.db.delete(record)
    await ctx.db.commit()
