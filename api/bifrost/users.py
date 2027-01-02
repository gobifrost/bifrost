"""
bifrost/users.py - User management SDK

Provides Python API for user operations from workflows.

Inside an engine child these operations go through the worker's private Unix
socket (the parent serves the real HTTP endpoints); external callers use HTTP.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ._context import register_secret

from ._errors import UserError
from .client import get_client, raise_for_status_with_detail
from .models import UserPublic


class MagicLoginLink(BaseModel):
    # Pydantic can abbreviate inputs in errors before the engine can mask them.
    model_config = ConfigDict(hide_input_in_errors=True)

    link_id: str
    url: str = Field(repr=False)
    expires_at: datetime


class users:
    """
    User management operations.

    All methods are async and must be awaited.
    """

    @staticmethod
    async def list(
        org_id: str | None = None,
        include_inactive: bool = False,
    ) -> list[UserPublic]:
        """
        List users.

        Admin users can list all users across all organizations.
        Non-admin users can only list users in their own organization.

        Args:
            org_id: Optional organization ID to filter by (admin only)
            include_inactive: Include inactive (disabled) users (default: False)

        Returns:
            list[UserPublic]: List of user objects

        Raises:
            PermissionError: If non-admin tries to list users from other orgs
            RuntimeError: If not authenticated

        Example:
            >>> from bifrost import users
            >>> all_users = await users.list()
            >>> org_users = await users.list(org_id="org-123")
            >>> all_including_disabled = await users.list(include_inactive=True)
        """
        client = get_client()
        params: dict[str, str] = {}
        if org_id:
            params["scope"] = org_id
        if include_inactive:
            params["include_inactive"] = "true"

        response = await client.engine_request("GET", "/api/users", params=params)
        raise_for_status_with_detail(response)
        data = response.json()
        return [UserPublic.model_validate(user) for user in data]

    @staticmethod
    async def get(user_id: str) -> UserPublic | None:
        """
        Get user by ID.

        Args:
            user_id: User ID (UUID or email)

        Returns:
            UserPublic | None: User object or None if not found

        Raises:
            RuntimeError: If not authenticated

        Example:
            >>> from bifrost import users
            >>> user = await users.get("user-123")
            >>> if user:
            ...     print(user.email)
        """
        client = get_client()
        response = await client.engine_request("GET", f"/api/users/{user_id}")
        if response.status_code == 404:
            return None
        raise_for_status_with_detail(response)
        return UserPublic.model_validate(response.json())

    @staticmethod
    async def require_active(emails: list[str], organization_id: str) -> UserPublic:
        """Match authenticated directory addresses to one active local user.

        Pass verified aliases from the provider directory, never message fields.
        This checks home organization only. It grants no impersonation rights.
        """
        addresses = {email.strip().lower() for email in emails if email.strip()}
        if not organization_id.strip() or not addresses:
            raise UserError("An organization and verified email are required.")
        match = None
        for address in sorted(addresses):
            if address.count("@") != 1 or any(c in address for c in "/?#%"):
                raise UserError("Invalid directory email.")
            user = await users.get(address)
            if user is None:
                continue
            if (
                not user.is_active or not user.is_verified or user.identity_kind is not None
                or user.organization_id != organization_id
                or user.email.lower() != address or (match and match.id != user.id)
            ):
                raise UserError("Could not verify a unique active user in the organization.")
            match = user
        if match is None:
            raise UserError("Could not verify a unique active user in the organization.")
        return match

    @staticmethod
    async def create(
        email: str,
        name: str,
        is_superuser: bool = False,
        org_id: str | None = None,
        is_active: bool = True,
        base_role_id: str | None = None,
    ) -> UserPublic:
        """
        Create a new user.

        Requires: Platform admin privileges

        Args:
            email: User email address
            name: User display name
            is_superuser: Whether user is a platform admin (default: False)
            org_id: Home organization ID. Required for all users, including platform admins.
            is_active: Whether the user is active (default: True)
            base_role_id: Explicit base role; omit to use the configured provisioning default.

        Returns:
            UserPublic: Created user object

        Raises:
            PermissionError: If user is not platform admin
            BifrostAPIError: If the API rejects the request, including HTTP 422 when org_id is missing.
            RuntimeError: If not authenticated

        Example:
            >>> from bifrost import users
            >>> user = await users.create(
            ...     email="john@example.com",
            ...     name="John Doe",
            ...     org_id="org-123"
            ... )
        """
        client = get_client()
        payload = {
            "email": email,
            "name": name,
            "is_superuser": is_superuser,
            "is_active": is_active,
        }
        if org_id:
            payload["organization_id"] = org_id
        if base_role_id is not None:
            payload["base_role_id"] = base_role_id

        response = await client.engine_request("POST", "/api/users", json=payload)
        raise_for_status_with_detail(response)
        return UserPublic.model_validate(response.json())

    @staticmethod
    async def update(user_id: str, **updates: Any) -> UserPublic:
        """
        Update a user.

        Requires: Platform admin privileges

        Args:
            user_id: User ID (UUID or email)
            **updates: Fields to update (email, name, is_active, is_superuser, etc.)

        Returns:
            UserPublic: Updated user object

        Raises:
            PermissionError: If user is not platform admin
            ValueError: If user not found or validation fails
            RuntimeError: If not authenticated

        Example:
            >>> from bifrost import users
            >>> user = await users.update("user-123", name="New Name", is_active=False)
        """
        client = get_client()
        response = await client.engine_request(
            "PATCH", f"/api/users/{user_id}", json=updates
        )
        if response.status_code == 404:
            raise ValueError(f"User not found: {user_id}")
        raise_for_status_with_detail(response)
        return UserPublic.model_validate(response.json())

    @staticmethod
    async def delete(user_id: str) -> bool:
        """
        Permanently delete a user.

        Requires: Platform admin privileges

        Args:
            user_id: User ID (UUID or email)

        Returns:
            bool: True if user was deleted

        Raises:
            PermissionError: If user is not platform admin
            ValueError: If user not found or trying to delete self
            RuntimeError: If not authenticated

        Example:
            >>> from bifrost import users
            >>> deleted = await users.delete("user-123")
        """
        client = get_client()
        response = await client.engine_request("DELETE", f"/api/users/{user_id}")
        if response.status_code == 404:
            raise ValueError(f"User not found: {user_id}")
        raise_for_status_with_detail(response)
        return True

    @staticmethod
    async def create_magic_link(
        target_user_id: str, *, redirect_path: str = "/", expires_in: int | None = None,
        display_name: str | None = None,
        branding_app_slug: str | None = None,
    ) -> MagicLoginLink:
        """Issue a sign-in link. Pass its URL directly to the delivery integration.

        Requires Issue Login Links in the recipient's organization. A workflow
        also needs the explicit Issue Login Links grant and a run identity with
        that permission. When supplied, branding_app_slug selects a readable app
        in that organization or a shared app. Its name and uploaded logo appear
        on the confirmation screen. display_name overrides only the button label.
        """
        body: dict[str, str | int | None] = {"redirect_path": redirect_path, "expires_in": expires_in}
        if display_name is not None:
            body["display_name"] = display_name
        if branding_app_slug is not None:
            body["branding_app_slug"] = branding_app_slug
        response = await get_client().engine_request(
            "POST", f"/api/users/{target_user_id}/magic-login-links", json=body,
        )
        raise_for_status_with_detail(response)
        payload = response.json()
        url = payload.get("url") if isinstance(payload, dict) else None
        if isinstance(url, str):
            # Register before model validation, whose errors can include input values.
            register_secret(url)
            _, separator, credential = url.rpartition("#token=")
            if separator:
                register_secret(credential)
        return MagicLoginLink.model_validate(payload)

    @staticmethod
    async def revoke_magic_link(link_id: str) -> None:
        """Revoke an unused sign-in link."""
        response = await get_client().engine_request("DELETE", f"/api/users/magic-login-links/{link_id}")
        raise_for_status_with_detail(response)
