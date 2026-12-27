"""Bifrost SDK — external thread operations from workflows."""
from __future__ import annotations

from .client import get_client, raise_for_status_with_detail
from types import EllipsisType
from typing import Literal

from .models import (
    AgentConversationAddress,
    ThreadAppendRequest,
    ThreadAppendResponse,
    ThreadPublic,
)


class threads:
    """External conversation thread operations."""

    @staticmethod
    async def append(
        address: AgentConversationAddress,
        *,
        external_message_id: str,
        content: str,
        author: str | None = None,
        sent: bool = False,
        organization_id: str | None = None,
        input_request_id: str | None = None,
    ) -> ThreadAppendResponse:
        """Append a provider message to an external conversation thread.

        ``author`` is passive display text only. It never selects an execution
        identity or grants authority.
        """
        request = ThreadAppendRequest.model_validate({
            "address": address,
            "external_message_id": external_message_id,
            "content": content,
            "author": author,
            "sent": sent,
            "organization_id": organization_id,
            "input_request_id": input_request_id,
        })
        response = await get_client().engine_request(
            "POST", "/api/threads/append", json=request.model_dump(mode="json"),
        )
        raise_for_status_with_detail(response)
        return ThreadAppendResponse.model_validate(response.json())

    @staticmethod
    async def get(thread_id: str) -> ThreadPublic:
        """Read one thread the caller is permitted to view."""
        response = await get_client().engine_request("GET", f"/api/threads/{thread_id}")
        raise_for_status_with_detail(response)
        return ThreadPublic.model_validate(response.json())

    @staticmethod
    async def share(
        thread_id: str,
        *,
        user_ids: list[str] | None = None,
        role_ids: list[str] | None = None,
    ) -> ThreadPublic:
        """Grant persistent thread access to users or role members."""
        response = await get_client().engine_request(
            "POST",
            f"/api/threads/{thread_id}/share",
            json={"user_ids": user_ids or [], "role_ids": role_ids or []},
        )
        raise_for_status_with_detail(response)
        return ThreadPublic.model_validate(response.json())

    @staticmethod
    async def revoke(thread_id: str, grant_id: str) -> None:
        """Revoke one persistent thread access grant."""
        response = await get_client().engine_request(
            "DELETE", f"/api/threads/{thread_id}/share/{grant_id}",
        )
        raise_for_status_with_detail(response)

    @staticmethod
    async def update(
        thread_id: str,
        *,
        status: Literal["open", "waiting", "done"] | EllipsisType = ...,
        assignee_user_id: str | None | EllipsisType = ...,
    ) -> ThreadPublic:
        """Update owner-managed thread status or assignment."""
        body: dict[str, str | None] = {}
        if status is not ...:
            body["status"] = status
        if assignee_user_id is not ...:
            body["assignee_user_id"] = assignee_user_id
        response = await get_client().engine_request(
            "PATCH",
            f"/api/threads/{thread_id}",
            json=body,
        )
        raise_for_status_with_detail(response)
        return ThreadPublic.model_validate(response.json())
