"""Business logic for reusable AI provider connections and model profiles."""

from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit
from uuid import UUID

from cryptography.fernet import Fernet
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload, with_expression

from src.config import get_settings
from src.models.contracts.ai_models import AIModelAssignmentKey, AIProviderKind
from src.models.contracts.artifacts import ModelCapabilities
from src.models.contracts.llm import EmbeddingProtocol, LLMModelInfo
from src.models.orm.agents import Agent
from src.models.orm.ai_models import (
    AIEmbeddingConfig,
    AIModelAssignment,
    AIModelProfile,
    AIProviderConnection,
)
from src.services.model_catalog import (
    NATIVE_CATALOG_IDS,
    CatalogModel,
    ModelRoute,
    get_model_catalog,
)
from src.services.opencode_go import (
    OPENCODE_GO_DEFAULT_ENDPOINT,
    opencode_go_anthropic_endpoint,
    opencode_go_extra_headers,
    opencode_go_known_wire_api,
)

if TYPE_CHECKING:
    from src.services.embeddings.base import EmbeddingConfig
    from src.services.llm.base import LLMConfig
    from src.services.provider_catalog_service import ProviderTestResult

logger = logging.getLogger(__name__)

_CONNECTION_PROFILE_COUNT = (
    select(func.count(AIModelProfile.id))
    .where(AIModelProfile.connection_id == AIProviderConnection.id)
    .correlate_except(AIModelProfile)
    .scalar_subquery()
)
_PROFILE_AGENT_COUNT = (
    select(func.count(Agent.id))
    .where(Agent.llm_profile_id == AIModelProfile.id)
    .correlate_except(Agent)
    .scalar_subquery()
)

OPENROUTER_DEFAULT_ENDPOINT = "https://openrouter.ai/api/v1"
PROVIDER_DEFAULT_ENDPOINTS: dict[AIProviderKind, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "google": "https://generativelanguage.googleapis.com",
    "openrouter": OPENROUTER_DEFAULT_ENDPOINT,
    "opencode_go": OPENCODE_GO_DEFAULT_ENDPOINT,
}
ASSIGNMENT_KEYS: tuple[AIModelAssignmentKey, ...] = (
    "primary",
    "summarization",
    "tuning",
    "image_generation",
    "video_generation",
    "chat_default",
)

#: Maximum profiles in a resolved failover chain (primary + fallbacks).
#: Bounds worst-case spend and added latency: each chain member only runs
#: after the previous one exhausted its own 6-attempt / 60s transport budget.
MAX_FAILOVER_CHAIN_LENGTH = 3
# A profile check that has not answered by then is reported as failed.
PROFILE_VERIFY_TIMEOUT_SECONDS = 30


@dataclass(frozen=True)
class ProviderConnectionTestConfig:
    provider: AIProviderKind
    api_key: str
    endpoint: str | None


@dataclass(frozen=True)
class ModelProfileMergeResult:
    profile: AIModelProfile
    merged_profile_ids: tuple[UUID, ...]
    reassigned_agent_count: int
    reassigned_assignment_keys: tuple[AIModelAssignmentKey, ...]


def catalog_model_info(model: CatalogModel) -> LLMModelInfo:
    cost = model.cost
    return LLMModelInfo(
        id=model.id,
        display_name=model.name,
        output_modalities=model.output_modalities or None,
        input_modalities=model.input_modalities or None,
        context_window=model.context_window,
        max_output_tokens=model.max_output_tokens,
        input_price=str(cost.input) if cost and cost.input is not None else None,
        output_price=str(cost.output) if cost and cost.output is not None else None,
        cache_read_price=(
            str(cost.cache_read) if cost and cost.cache_read is not None else None
        ),
        tool_call=model.tool_call,
        reasoning_choices=model.reasoning_choices,
    )


class AIModelService:
    """Manage named provider connections, reusable profiles, and global assignments."""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.settings = get_settings()

    def _get_fernet(self) -> Fernet:
        key_bytes = self.settings.secret_key.encode()[:32].ljust(32, b"0")
        return Fernet(base64.urlsafe_b64encode(key_bytes))

    def encrypt_api_key(self, api_key: str) -> str:
        if not api_key or not api_key.strip():
            raise ValueError("API key is required")
        return self._get_fernet().encrypt(api_key.strip().encode()).decode()

    def decrypt_api_key(self, encrypted_api_key: str) -> str:
        return self._get_fernet().decrypt(encrypted_api_key.encode()).decode()

    async def _ensure_unique_connection_name(
        self, name: str, *, exclude_id: UUID | None = None
    ) -> None:
        statement = select(AIProviderConnection).where(
            func.lower(AIProviderConnection.name) == name.casefold()
        )
        if exclude_id:
            statement = statement.where(AIProviderConnection.id != exclude_id)
        existing = (await self.session.execute(statement)).scalars().first()
        if existing:
            raise ValueError("Provider connection name already exists")

    async def _ensure_unique_profile_name(
        self, name: str, *, exclude_id: UUID | None = None
    ) -> None:
        statement = select(AIModelProfile).where(
            func.lower(AIModelProfile.name) == name.casefold()
        )
        if exclude_id:
            statement = statement.where(AIModelProfile.id != exclude_id)
        existing = (await self.session.execute(statement)).scalars().first()
        if existing:
            raise ValueError("Model profile name already exists")

    @staticmethod
    def _validate_default_max_tokens(value: int | None) -> None:
        if value is not None and not 1 <= value <= 200000:
            raise ValueError("Profile default_max_tokens must be between 1 and 200000")

    async def _validate_failover(
        self, profile_id: UUID | None, failover_profile_id: UUID
    ) -> None:
        """Reject missing targets, self-references, cycles, and over-long chains.

        ``profile_id`` is None when the pointing profile does not exist yet
        (create path), where a cycle is impossible and only existence matters.
        Column-only reads keep this safe on the async session.
        """
        target = await self.session.get(AIModelProfile, failover_profile_id)
        if target is None:
            raise LookupError("Failover model profile not found")
        if profile_id is None:
            return
        if failover_profile_id == profile_id:
            raise ValueError("A model profile cannot fail over to itself")
        # Forward walk from the new target: must not loop back, and the
        # longest chain through the new edge must fit the cap. Inbound depth
        # counts profiles already pointing (transitively) at this profile.
        seen: set[UUID] = {profile_id}
        current_id: UUID | None = failover_profile_id
        while current_id is not None:
            if current_id in seen:
                raise ValueError("Failover selection would create a cycle")
            seen.add(current_id)
            row = await self.session.get(AIModelProfile, current_id)
            current_id = row.failover_profile_id if row is not None else None
        inbound = await self._inbound_failover_depth(profile_id, frozenset(seen))
        if inbound + len(seen) > MAX_FAILOVER_CHAIN_LENGTH:
            raise ValueError(
                "Failover chain would exceed "
                f"{MAX_FAILOVER_CHAIN_LENGTH} profiles"
            )

    async def _inbound_failover_depth(
        self, profile_id: UUID, excluded: frozenset[UUID]
    ) -> int:
        """Longest path of profiles pointing (transitively) at ``profile_id``.

        ``excluded`` holds the new edge's downstream members, so legacy rows
        cannot loop the walk. Depth 0 means nothing points at the profile.
        """
        best = 0
        rows = (
            await self.session.execute(
                select(AIModelProfile.id).where(
                    AIModelProfile.failover_profile_id == profile_id
                )
            )
        ).all()
        for (dependent_id,) in rows:
            if dependent_id in excluded:
                continue
            depth = 1 + await self._inbound_failover_depth(
                dependent_id, excluded | {dependent_id}
            )
            best = max(best, depth)
        return best

    def normalize_endpoint(
        self, provider: AIProviderKind, endpoint: str | None
    ) -> str | None:
        value = endpoint.strip().rstrip("/") if endpoint else None
        if value:
            return value
        if provider == "openai_compatible":
            raise ValueError("Endpoint is required for OpenAI-compatible providers")
        return PROVIDER_DEFAULT_ENDPOINTS[provider]

    async def _link_catalog_provider(
        self,
        provider: AIProviderKind,
        endpoint: str | None,
        catalog_provider_id: str | None,
    ) -> tuple[str | None, str | None]:
        """Resolve a connection's endpoint and catalog link.

        A named catalog provider must use the adapter the catalog assigns it
        and defaults to the catalog's endpoint; pointing it elsewhere leaves
        the connection unlinked. Without one, a native
        connection on its provider's own endpoint is linked to that catalog
        provider; any other endpoint stays unlinked.
        """
        if catalog_provider_id:
            entry = (await get_model_catalog(self.session)).provider(catalog_provider_id)
            if entry is None or entry.adapter is None:
                raise ValueError(
                    f"'{catalog_provider_id}' is not a provider Bifrost can connect to"
                )
            if entry.adapter != provider:
                raise ValueError(
                    f"{entry.name} uses the '{entry.adapter}' adapter, not '{provider}'"
                )
            catalog_endpoint = self.normalize_endpoint(provider, entry.endpoint)
            normalized = self.normalize_endpoint(provider, endpoint or entry.endpoint)
            # The catalog describes the provider's own endpoint only; a
            # different one (a proxy, Azure) is a custom connection.
            return normalized, catalog_provider_id if normalized == catalog_endpoint else None
        normalized = self.normalize_endpoint(provider, endpoint)
        native_id = NATIVE_CATALOG_IDS.get(provider)
        if native_id is None:
            return normalized, None
        if provider in ("openrouter", "opencode_go") or normalized == PROVIDER_DEFAULT_ENDPOINTS[provider]:
            return normalized, native_id
        return normalized, None

    def client_provider(self, provider: AIProviderKind) -> str:
        if provider in ("openrouter", "openai_compatible", "opencode_go"):
            return "openai"
        return provider

    def embedding_client_endpoint(
        self, provider: AIProviderKind, endpoint: str | None
    ) -> str | None:
        if provider == "openai" and endpoint in (None, "https://api.openai.com/v1"):
            return None
        return endpoint

    def embedding_protocol_endpoint(
        self, connection: AIProviderConnection, protocol: EmbeddingProtocol
    ) -> str | None:
        if protocol == "cohere" and connection.catalog_provider_id == "cohere":
            return "https://api.cohere.com/v2"
        return self.embedding_client_endpoint(connection.provider, connection.endpoint)

    def embedding_client_config(
        self,
        connection: AIProviderConnection,
        model: str,
        protocol: EmbeddingProtocol,
        *,
        dimensions: int = 1536,
    ) -> EmbeddingConfig:
        from src.services.embeddings.base import EmbeddingConfig

        if self.client_provider(connection.provider) != "openai":
            raise ValueError("Embeddings require an OpenAI-compatible provider connection.")
        endpoint = self.embedding_protocol_endpoint(connection, protocol)
        if protocol == "cohere":
            url = urlsplit(endpoint or "")
            if not url.netloc or not url.path.rstrip("/").endswith("/v2") or url.query or url.fragment:
                raise ValueError(
                    "For the Cohere API, select a Cohere connection or use an endpoint "
                    "ending in /v2. In Microsoft Foundry, use /providers/cohere/v2."
                )
        return EmbeddingConfig(
            api_key=self.decrypt_api_key(connection.encrypted_api_key),
            model=model,
            dimensions=dimensions,
            endpoint=endpoint,
            protocol=protocol,
        )

    async def resolve_config(
        self,
        *,
        profile_id: UUID | None = None,
        profile_name: str | None = None,
        assignment_key: AIModelAssignmentKey = "primary",
    ) -> LLMConfig:
        """Resolve a profile UUID or assignment key into decrypted runtime LLM config."""
        profile = await self._resolve_head_profile(
            profile_id=profile_id,
            profile_name=profile_name,
            assignment_key=assignment_key,
        )
        return await self._config_for_profile(profile)

    async def resolve_chain(
        self,
        *,
        profile_id: UUID | None = None,
        profile_name: str | None = None,
        assignment_key: AIModelAssignmentKey = "primary",
    ) -> list[LLMConfig]:
        """Resolve a profile plus its failover pointers into runtime configs.

        Returns the primary config first, then one config per fallback hop,
        truncated to ``MAX_FAILOVER_CHAIN_LENGTH``. Cycle-safe: a visited
        profile ends the walk instead of looping.

        Members that fail to resolve (unreachable endpoint during transport
        detection, bad key, unknown provider) are skipped with a warning so
        a dead primary does not wedge the chain — the failure that failover
        exists for. When nothing resolves, the head member's error is raised
        unchanged so misconfiguration still surfaces loudly.
        """
        head = await self._resolve_head_profile(
            profile_id=profile_id,
            profile_name=profile_name,
            assignment_key=assignment_key,
        )
        configs: list[LLMConfig] = []
        errors: list[Exception] = []
        seen: set[UUID] = set()
        # Hop-by-hop reloads: relationship lazy-loading is unavailable on the
        # async session, so each fallback hop is an explicit fetch.
        current: AIModelProfile | None = head
        while current is not None and len(configs) < MAX_FAILOVER_CHAIN_LENGTH:
            if current.id in seen:
                break
            seen.add(current.id)
            try:
                configs.append(await self._config_for_profile(current))
            except Exception as exc:
                errors.append(exc)
                logger.warning(
                    "ai_model_chain_skip",
                    extra={
                        "profile_id": str(current.id),
                        "profile_name": current.name,
                        "error_type": type(exc).__name__,
                        "error": str(exc)[:300],
                    },
                )
            next_id = current.failover_profile_id
            current = await self._resolve_head_profile(profile_id=next_id) if next_id is not None else None
        if not configs and errors:
            raise errors[0]
        return configs

    async def _resolve_head_profile(
        self,
        *,
        profile_id: UUID | None = None,
        profile_name: str | None = None,
        assignment_key: AIModelAssignmentKey = "primary",
    ) -> AIModelProfile:
        """Resolve a profile UUID, name, or assignment key into its ORM row."""
        if profile_id is not None and profile_name is not None:
            raise ValueError("Specify either a model profile id or name, not both")
        if profile_id is not None:
            profile = (
                (
                    await self.session.execute(
                        select(AIModelProfile)
                        .options(
                            joinedload(AIModelProfile.connection),
                        )
                        .where(AIModelProfile.id == profile_id)
                    )
                )
                .scalars()
                .first()
            )
            if profile is None:
                raise LookupError("Model profile not found")
        elif profile_name is not None:
            trimmed_profile_name = profile_name.strip()
            if not trimmed_profile_name:
                raise ValueError("Model profile name cannot be blank")
            profile = (
                (
                    await self.session.execute(
                        select(AIModelProfile)
                        .options(
                            joinedload(AIModelProfile.connection),
                        )
                        .where(
                            func.lower(AIModelProfile.name)
                            == trimmed_profile_name.casefold()
                        )
                    )
                )
                .scalars()
                .first()
            )
            if profile is None:
                raise ValueError(
                    f"Model profile '{trimmed_profile_name}' was not found"
                )
        else:
            assignment = (
                (
                    await self.session.execute(
                        select(AIModelAssignment)
                        .options(
                            joinedload(AIModelAssignment.profile).joinedload(
                                AIModelProfile.connection
                            ),
                        )
                        .where(AIModelAssignment.assignment_key == assignment_key)
                    )
                )
                .scalars()
                .first()
            )
            if not assignment:
                raise ValueError(
                    f"LLM model assignment '{assignment_key}' is not configured. "
                    "Please configure AI model profiles in System Settings > AI Configuration."
                )
            profile = assignment.profile

        return profile

    async def _config_for_profile(self, profile: AIModelProfile) -> LLMConfig:
        """Build the decrypted runtime config for one profile row."""
        from src.services.llm.base import LLMConfig

        connection = profile.connection
        provider = self.client_provider(connection.provider)
        endpoint = connection.endpoint
        openai_transport = profile.openai_transport
        if provider not in ("openai", "anthropic", "google"):
            raise ValueError(f"Unsupported LLM provider '{connection.provider}'.")

        api_key = self.decrypt_api_key(connection.encrypted_api_key)
        if not api_key:
            raise ValueError(
                f"No API key configured for LLM provider connection '{connection.name}'. "
                "Please configure the API key in System Settings > AI Configuration."
            )

        if connection.provider == "opencode_go":
            # The Go catalog spreads models across three wire surfaces; route
            # each model to the one its catalog entry documents. The Messages
            # surface needs the Anthropic client and its own base URL.
            # Models newer than the documented catalog carry a persisted
            # probed surface; only unmapped models pay for one probe, once.
            wire_api = profile.wire_api or opencode_go_known_wire_api(profile.model)
            if wire_api is None:
                from src.services.opencode_go_detection import (
                    detect_opencode_go_wire_api,
                )

                wire_api = await detect_opencode_go_wire_api(
                    api_key=api_key,
                    endpoint=connection.endpoint,
                    model=profile.model,
                )
                profile.wire_api = wire_api
                profile.updated_at = datetime.now(timezone.utc)
                await self.session.flush()
            if wire_api == "messages":
                provider = "anthropic"
                endpoint = opencode_go_anthropic_endpoint(endpoint)
            else:
                openai_transport = wire_api

        route = await self._catalog_route(connection, profile.model)
        if route is not None:
            # The catalog documents which API this model is served on, which
            # may differ per model on one gateway; no transport probe needed.
            provider = route.provider
            endpoint = route.endpoint
            openai_transport = route.openai_transport
        elif connection.provider == "openai_compatible" and openai_transport is None:
            from src.services.openai_transport_detection import (
                detect_openai_transport,
            )

            openai_transport = await detect_openai_transport(
                api_key=api_key,
                endpoint=connection.endpoint,
                model=profile.model,
            )
            profile.openai_transport = openai_transport
            profile.updated_at = datetime.now(timezone.utc)
            await self.session.flush()

        return LLMConfig(
            provider=provider,
            model=profile.model,
            api_key=api_key,
            endpoint=endpoint,
            openai_transport=openai_transport,
            provider_connection_id=connection.id,
            model_profile_id=profile.id,
            model_profile_updated_at=profile.updated_at,
            provider_connection_updated_at=connection.updated_at,
            anthropic_prompt_cache_supported=profile.anthropic_prompt_cache_supported,
            default_max_tokens=profile.default_max_tokens,
            catalog_provider_id=connection.catalog_provider_id,
            reasoning_effort=profile.reasoning_effort,
        )

    async def list_chat_profiles(self) -> tuple[list[AIModelProfile], UUID | None]:
        """Return profiles enabled for Chat plus the configured default profile id."""
        profiles = list(
            (
                await self.session.execute(
                    select(AIModelProfile)
                    .options(
                        joinedload(AIModelProfile.connection),
                    )
                    .where(AIModelProfile.enabled_for_chat.is_(True))
                    .order_by(func.lower(AIModelProfile.name))
                )
            )
            .unique()
            .scalars()
            .all()
        )
        assignment = (
            (
                await self.session.execute(
                    select(AIModelAssignment.profile_id).where(
                        AIModelAssignment.assignment_key == "chat_default"
                    )
                )
            )
            .scalars()
            .first()
        )
        return profiles, assignment

    async def profile_capabilities(self, profile: AIModelProfile) -> ModelCapabilities:
        """Chat capabilities for a profile.

        An administrator's stored record wins while it still matches the
        profile's exact provider, endpoint, and model; otherwise the catalog
        entry answers; otherwise the capabilities are unknown.
        """
        # Lazy: that module imports the LLM package, whose public factory
        # resolves profiles through this service.
        from src.services.model_capabilities import (
            catalog_capabilities,
            normalize_capabilities,
        )

        target = {
            "provider": profile.connection.provider,
            "model": profile.model,
            "endpoint": profile.connection.endpoint,
        }
        stored = normalize_capabilities(
            ModelCapabilities.model_validate(profile.capabilities)
            if profile.capabilities
            else None,
            **target,
        )
        if stored.source != "unknown":
            return stored
        entry = await self.catalog_model_for(profile)
        return catalog_capabilities(entry, **target) if entry else stored

    async def resolve_chat_profile(
        self,
        profile_id: UUID | None = None,
    ) -> tuple[AIModelProfile, LLMConfig, ModelCapabilities]:
        """Resolve an explicit Chat profile UUID or the default Chat assignment."""
        if profile_id is not None:
            profile = await self._resolve_head_profile(profile_id=profile_id)
        else:
            assignment = (
                (
                    await self.session.execute(
                        select(AIModelAssignment)
                        .options(
                            joinedload(AIModelAssignment.profile).joinedload(
                                AIModelProfile.connection
                            ),
                        )
                        .where(AIModelAssignment.assignment_key == "chat_default")
                    )
                )
                .unique()
                .scalars()
                .first()
            )
            if not assignment:
                raise ValueError(
                    "Default Chat model profile is not configured. "
                    "Please configure AI model profiles in System Settings > AI Configuration."
                )
            profile = assignment.profile

        if not profile.enabled_for_chat:
            raise ValueError(f"Model profile '{profile.name}' is not enabled for Chat.")

        config = await self._config_for_profile(profile)
        return profile, config, await self.profile_capabilities(profile)

    async def list_connections(self) -> list[AIProviderConnection]:
        return list(
            (
                await self.session.execute(
                    select(AIProviderConnection)
                    .options(
                        with_expression(AIProviderConnection.profile_count, _CONNECTION_PROFILE_COUNT)
                    )
                    .order_by(
                        func.lower(AIProviderConnection.name)
                    )
                )
            )
            .unique()
            .scalars()
            .all()
        )

    async def get_connection(self, connection_id: UUID) -> AIProviderConnection:
        connection = (
            (
                await self.session.execute(
                    select(AIProviderConnection)
                    .options(
                        with_expression(AIProviderConnection.profile_count, _CONNECTION_PROFILE_COUNT)
                    )
                    .where(AIProviderConnection.id == connection_id)
                )
            )
            .unique()
            .scalars()
            .first()
        )
        if not connection:
            raise LookupError("Provider connection not found")
        return connection

    async def create_connection(
        self,
        *,
        name: str,
        provider: AIProviderKind,
        api_key: str,
        endpoint: str | None,
        catalog_provider_id: str | None = None,
    ) -> AIProviderConnection:
        trimmed_name = name.strip()
        if not trimmed_name:
            raise ValueError("Provider connection name is required")
        await self._ensure_unique_connection_name(trimmed_name)
        endpoint, catalog_provider_id = await self._link_catalog_provider(
            provider, endpoint, catalog_provider_id
        )
        connection = AIProviderConnection(
            name=trimmed_name,
            provider=provider,
            endpoint=endpoint,
            catalog_provider_id=catalog_provider_id,
            encrypted_api_key=self.encrypt_api_key(api_key),
        )
        self.session.add(connection)
        await self.session.flush()
        return connection

    async def update_connection(
        self,
        connection_id: UUID,
        *,
        name: str | None = None,
        provider: AIProviderKind | None = None,
        api_key: str | None = None,
        endpoint: str | None = None,
        endpoint_provided: bool = False,
        catalog_provider_id: str | None = None,
        catalog_provider_id_provided: bool = False,
    ) -> AIProviderConnection:
        connection = await self.get_connection(connection_id)
        if name is not None:
            trimmed_name = name.strip()
            if not trimmed_name:
                raise ValueError("Provider connection name is required")
            await self._ensure_unique_connection_name(
                trimmed_name, exclude_id=connection.id
            )
            connection.name = trimmed_name
        transport_may_change = (
            provider is not None
            or endpoint_provided
            or api_key is not None
            or catalog_provider_id_provided
        )
        if provider is not None:
            connection.provider = provider
        if provider is not None or endpoint_provided or catalog_provider_id_provided:
            connection.endpoint, connection.catalog_provider_id = (
                await self._link_catalog_provider(
                    connection.provider,
                    endpoint,
                    # A new provider or endpoint re-infers the link unless the
                    # caller names the catalog provider it now belongs to.
                    catalog_provider_id if catalog_provider_id_provided else None,
                )
            )
        if api_key is not None:
            connection.encrypted_api_key = self.encrypt_api_key(api_key)
        if transport_may_change:
            connection.anthropic_prompt_cache_supported = None
            await self.session.execute(
                update(AIModelProfile)
                .where(AIModelProfile.connection_id == connection.id)
                .values(openai_transport=None, wire_api=None, anthropic_prompt_cache_supported=None)
            )
        connection.updated_at = datetime.now(timezone.utc)
        await self.session.flush()
        return connection

    async def delete_connection(self, connection_id: UUID) -> None:
        connection = await self.get_connection(connection_id)
        profile_count = (
            await self.session.execute(
                select(func.count())
                .select_from(AIModelProfile)
                .where(AIModelProfile.connection_id == connection.id)
            )
        ).scalar_one()
        if profile_count:
            raise ValueError("Provider connection is used by model profiles")
        embedding_count = (
            await self.session.execute(
                select(func.count())
                .select_from(AIEmbeddingConfig)
                .where(AIEmbeddingConfig.connection_id == connection.id)
            )
        ).scalar_one()
        if embedding_count:
            raise ValueError(
                "Provider connection is used by the embedding configuration"
            )
        await self.session.delete(connection)
        await self.session.flush()

    async def list_profiles(self) -> list[AIModelProfile]:
        return list(
            (
                await self.session.execute(
                    select(AIModelProfile)
                    .options(
                        selectinload(AIModelProfile.failover_profile),
                        selectinload(AIModelProfile.assignments)
                        .load_only(AIModelAssignment.assignment_key, raiseload=True)
                        .raiseload("*"),
                        with_expression(AIModelProfile.referenced_agent_count, _PROFILE_AGENT_COUNT),
                    )
                    .order_by(func.lower(AIModelProfile.name))
                )
            )
            .unique()
            .scalars()
            .all()
        )

    async def get_profile(self, profile_id: UUID) -> AIModelProfile:
        profile = (
            (
                await self.session.execute(
                    select(AIModelProfile)
                    .options(
                        joinedload(AIModelProfile.connection),
                        selectinload(AIModelProfile.failover_profile),
                        selectinload(AIModelProfile.assignments)
                        .load_only(AIModelAssignment.assignment_key, raiseload=True)
                        .raiseload("*"),
                        with_expression(AIModelProfile.referenced_agent_count, _PROFILE_AGENT_COUNT),
                    )
                    .where(AIModelProfile.id == profile_id)
                    .execution_options(populate_existing=True)
                )
            )
            .unique()
            .scalars()
            .first()
        )
        if not profile:
            raise LookupError("Model profile not found")
        return profile

    async def create_profile(
        self,
        *,
        name: str,
        connection_id: UUID,
        model: str,
        capabilities: ModelCapabilities | None,
        enabled_for_chat: bool,
        default_max_tokens: int | None = None,
        failover_profile_id: UUID | None = None,
        reasoning_effort: str | None = None,
    ) -> AIModelProfile:
        trimmed_name = name.strip()
        trimmed_model = model.strip()
        if not trimmed_name:
            raise ValueError("Model profile name is required")
        if not trimmed_model:
            raise ValueError("Model id is required")
        self._validate_default_max_tokens(default_max_tokens)
        await self._ensure_unique_profile_name(trimmed_name)
        connection = await self.get_connection(connection_id)
        await self._validate_reasoning_effort(connection, trimmed_model, reasoning_effort)
        if failover_profile_id is not None:
            await self._validate_failover(None, failover_profile_id)
        is_first_profile = (
            await self.session.execute(select(AIModelProfile.id).limit(1))
        ).scalar_one_or_none() is None
        profile = AIModelProfile(
            name=trimmed_name,
            connection_id=connection_id,
            model=trimmed_model,
            capabilities=capabilities.model_dump(mode="json") if capabilities else None,
            enabled_for_chat=enabled_for_chat or is_first_profile,
            default_max_tokens=default_max_tokens,
            failover_profile_id=failover_profile_id,
            reasoning_effort=reasoning_effort,
        )
        self.session.add(profile)
        await self.session.flush()
        if is_first_profile:
            self.session.add_all(
                [
                    AIModelAssignment(
                        assignment_key=assignment_key,
                        profile_id=profile.id,
                    )
                    for assignment_key in ASSIGNMENT_KEYS
                ]
            )
            await self.session.flush()
        elif enabled_for_chat and not await self.has_assignment("chat_default"):
            assignment = AIModelAssignment(
                assignment_key="chat_default",
                profile_id=profile.id,
            )
            self.session.add(assignment)
            await self.session.flush()
        return await self.get_profile(profile.id)

    async def update_profile(
        self,
        profile_id: UUID,
        *,
        name: str | None = None,
        connection_id: UUID | None = None,
        model: str | None = None,
        capabilities: ModelCapabilities | None = None,
        capabilities_provided: bool = False,
        enabled_for_chat: bool | None = None,
        default_max_tokens: int | None = None,
        default_max_tokens_provided: bool = False,
        failover_profile_id: UUID | None = None,
        failover_profile_id_provided: bool = False,
        reasoning_effort: str | None = None,
        reasoning_effort_provided: bool = False,
    ) -> AIModelProfile:
        profile = await self.get_profile(profile_id)
        if name is not None:
            trimmed_name = name.strip()
            if not trimmed_name:
                raise ValueError("Model profile name is required")
            await self._ensure_unique_profile_name(trimmed_name, exclude_id=profile.id)
            profile.name = trimmed_name
        if connection_id is not None:
            await self.get_connection(connection_id)
            profile.connection_id = connection_id
            profile.openai_transport = None
            profile.wire_api = None
            profile.anthropic_prompt_cache_supported = None
        if model is not None:
            trimmed_model = model.strip()
            if not trimmed_model:
                raise ValueError("Model id is required")
            profile.model = trimmed_model
            profile.openai_transport = None
            profile.wire_api = None
            profile.anthropic_prompt_cache_supported = None
        if reasoning_effort_provided:
            profile.reasoning_effort = reasoning_effort
        if connection_id is not None or model is not None or reasoning_effort_provided:
            # A model change must not keep a choice the new model rejects.
            await self._validate_reasoning_effort(
                await self.get_connection(profile.connection_id),
                profile.model,
                profile.reasoning_effort,
            )
        if capabilities_provided:
            profile.capabilities = (
                capabilities.model_dump(mode="json") if capabilities else None
            )
        if default_max_tokens_provided:
            self._validate_default_max_tokens(default_max_tokens)
            profile.default_max_tokens = default_max_tokens
        if failover_profile_id_provided:
            if failover_profile_id is not None:
                await self._validate_failover(profile.id, failover_profile_id)
            profile.failover_profile_id = failover_profile_id
        if enabled_for_chat is not None:
            if not enabled_for_chat and await self._profile_has_assignment(
                profile.id, "chat_default"
            ):
                raise ValueError("The default chat profile must stay enabled for chat")
            profile.enabled_for_chat = enabled_for_chat
            if enabled_for_chat and not await self.has_assignment("chat_default"):
                assignment = AIModelAssignment(
                    assignment_key="chat_default",
                    profile_id=profile.id,
                )
                self.session.add(assignment)
        profile.updated_at = datetime.now(timezone.utc)
        await self.session.flush()
        return await self.get_profile(profile.id)

    async def delete_profile(self, profile_id: UUID) -> None:
        profile = await self.get_profile(profile_id)
        if await self._profile_has_any_assignment(profile.id):
            raise ValueError("Model profile is used by assignments")
        if profile.referenced_agent_count:
            raise ValueError("Model profile is used by agents")
        fallback_users = await self._failover_dependents(profile.id)
        if fallback_users:
            names = ", ".join(sorted(fallback_users))
            raise ValueError(
                f"Model profile is used as a failover by: {names}. "
                "Clear those failover selections first."
            )
        await self.session.delete(profile)
        await self.session.flush()

    async def merge_profiles(
        self,
        *,
        profile_ids: list[UUID],
        target_profile_id: UUID,
    ) -> ModelProfileMergeResult:
        selected_ids = set(profile_ids)
        if len(selected_ids) != len(profile_ids):
            raise ValueError("Profile selection must not contain duplicates")
        if len(selected_ids) < 2:
            raise ValueError("Select at least two model profiles to merge")
        if target_profile_id not in selected_ids:
            raise ValueError("Target profile must be included in the profile selection")

        profiles = list(
            (
                await self.session.execute(
                    select(AIModelProfile)
                    .where(AIModelProfile.id.in_(selected_ids))
                    .with_for_update(of=AIModelProfile)
                )
            )
            .unique()
            .scalars()
            .all()
        )
        if len(profiles) != len(selected_ids):
            raise LookupError("One or more model profiles were not found")

        target = next(
            profile for profile in profiles if profile.id == target_profile_id
        )
        source_ids = selected_ids - {target_profile_id}
        preserve_chat = any(profile.enabled_for_chat for profile in profiles)

        assignments = list(
            (
                await self.session.execute(
                    select(AIModelAssignment)
                    .where(AIModelAssignment.profile_id.in_(source_ids))
                    .with_for_update(of=AIModelAssignment)
                )
            )
            .scalars()
            .all()
        )
        for assignment in assignments:
            assignment.profile = target

        agents = list(
            (
                await self.session.execute(
                    select(Agent)
                    .where(Agent.llm_profile_id.in_(source_ids))
                    .with_for_update(of=Agent)
                )
            )
            .scalars()
            .all()
        )
        for agent in agents:
            agent.llm_profile = target

        # Failover pointers follow successor semantics like assignments and
        # agents: inbound references to deleted sources move to the target.
        # The target inherits a deleted source's own fallback only when it
        # has none, and never itself.
        by_id = {profile.id: profile for profile in profiles}
        inbound = list(
            (
                await self.session.execute(
                    select(AIModelProfile)
                    .where(AIModelProfile.failover_profile_id.in_(source_ids))
                    .with_for_update(of=AIModelProfile)
                )
            )
            .unique()
            .scalars()
            .all()
        )
        for referrer in inbound:
            if referrer.id == target.id or referrer.id in source_ids:
                continue
            referrer.failover_profile_id = target.id
        if target.failover_profile_id in source_ids:
            inherited = by_id[target.failover_profile_id].failover_profile_id
            target.failover_profile_id = (
                None if inherited == target.id else inherited
            )
        touched = [referrer for referrer in inbound if referrer.id not in source_ids]
        touched.append(target)
        for touched_profile in touched:
            if touched_profile.failover_profile_id is not None:
                await self._validate_failover(
                    touched_profile.id, touched_profile.failover_profile_id
                )

        target.enabled_for_chat = preserve_chat
        target.updated_at = datetime.now(timezone.utc)
        for profile in profiles:
            if profile.id in source_ids:
                await self.session.delete(profile)
        await self.session.flush()

        merged_profile_ids = tuple(sorted(source_ids, key=str))
        assignment_keys = tuple(
            sorted(
                (assignment.assignment_key for assignment in assignments),
            )
        )
        return ModelProfileMergeResult(
            profile=await self.get_profile(target.id),
            merged_profile_ids=merged_profile_ids,
            reassigned_agent_count=len(agents),
            reassigned_assignment_keys=assignment_keys,
        )

    async def list_assignments(self) -> list[AIModelAssignment]:
        return list(
            (
                await self.session.execute(
                    select(AIModelAssignment)
                    .options(
                        joinedload(AIModelAssignment.profile).joinedload(
                            AIModelProfile.connection
                        ),
                        joinedload(AIModelAssignment.profile).joinedload(
                            AIModelProfile.failover_profile
                        ),
                        joinedload(AIModelAssignment.profile)
                        .selectinload(AIModelProfile.assignments)
                        .load_only(AIModelAssignment.assignment_key, raiseload=True)
                        .raiseload("*"),
                        joinedload(AIModelAssignment.profile)
                        .with_expression(AIModelProfile.referenced_agent_count, _PROFILE_AGENT_COUNT),
                    )
                    .order_by(AIModelAssignment.assignment_key)
                )
            )
            .unique()
            .scalars()
            .all()
        )

    async def set_assignment(
        self, assignment_key: AIModelAssignmentKey, profile_id: UUID
    ) -> AIModelAssignment:
        if assignment_key not in ASSIGNMENT_KEYS:
            raise ValueError("Unknown model assignment")
        profile = await self.get_profile(profile_id)
        if assignment_key == "chat_default" and not profile.enabled_for_chat:
            raise ValueError("Default chat assignment requires a chat-enabled profile")
        assignment = await self.session.get(AIModelAssignment, assignment_key)
        if assignment:
            assignment.profile = profile
            assignment.updated_at = datetime.now(timezone.utc)
        else:
            assignment = AIModelAssignment(
                assignment_key=assignment_key, profile_id=profile.id
            )
            self.session.add(assignment)
        await self.session.flush()
        return assignment

    async def clear_assignment(self, assignment_key: AIModelAssignmentKey) -> bool:
        if assignment_key in ("primary", "chat_default"):
            raise ValueError(f"The '{assignment_key}' assignment is required")
        result = await self.session.execute(
            delete(AIModelAssignment).where(
                AIModelAssignment.assignment_key == assignment_key
            )
        )
        await self.session.flush()
        return bool(result.rowcount)

    async def has_assignment(self, assignment_key: AIModelAssignmentKey) -> bool:
        return bool(
            (
                await self.session.execute(
                    select(AIModelAssignment.assignment_key).where(
                        AIModelAssignment.assignment_key == assignment_key
                    )
                )
            ).first()
        )

    async def test_connection_config(
        self, config: ProviderConnectionTestConfig
    ) -> ProviderTestResult:
        from src.services.provider_catalog_service import (
            ProviderCatalogService,
            ProviderTestResult,
        )

        service = ProviderCatalogService()
        provider = self.client_provider(config.provider)
        endpoint = self.normalize_endpoint(config.provider, config.endpoint)
        if provider == "openai":
            extra_headers = (
                opencode_go_extra_headers()
                if config.provider == "opencode_go"
                else None
            )
            return await service.list_openai(
                config.api_key, endpoint, extra_headers=extra_headers
            )
        if provider == "anthropic":
            return await service.list_anthropic(config.api_key, endpoint)
        if provider == "google":
            return await service.list_google(config.api_key, endpoint)
        return ProviderTestResult(
            success=False, message=f"Unknown provider: {config.provider}"
        )

    async def test_saved_connection(self, connection_id: UUID) -> ProviderTestResult:
        connection = await self.get_connection(connection_id)
        return await self.test_connection_config(
            ProviderConnectionTestConfig(
                provider=connection.provider,
                api_key=self.decrypt_api_key(connection.encrypted_api_key),
                endpoint=connection.endpoint,
            )
        )

    async def test_connection(self, connection_id: UUID) -> ProviderTestResult:
        """What a connection's Test runs: the real check on each of its profiles.

        A connection names no model, so with no profiles the only possible
        check is the provider's model listing, and the message says so.
        """
        from src.services.provider_catalog_service import ProviderTestResult

        connection = await self.get_connection(connection_id)
        profiles = (
            (
                await self.session.execute(
                    select(AIModelProfile.id, AIModelProfile.name)
                    .where(AIModelProfile.connection_id == connection.id)
                    .order_by(AIModelProfile.name)
                )
            )
            .all()
        )
        if not profiles:
            listing = await self.test_saved_connection(connection_id)
            return ProviderTestResult(
                listing.success,
                f"{listing.message} Add a model profile to test a real request.",
                listing.models,
            )
        failures = []
        warnings = []
        for profile_id, name in profiles:
            result = await self.verify_profile(profile_id)
            warnings.extend(f"{name}: {warning}" for warning in result.warnings)
            if not result.success:
                failures.append(f"{name}: {result.message}")
        if failures:
            return ProviderTestResult(False, " ".join(failures), warnings=warnings)
        names = [name for _, name in profiles]
        subject = names[0] if len(names) == 1 else f"All {len(names)} profiles"
        return ProviderTestResult(True, f"{subject} answered a test request.", warnings=warnings)

    async def verify_profile(self, profile_id: UUID) -> ProviderTestResult:
        """Send one short request through the profile's own runtime path.

        Listing ``/models`` proves little: some providers have no listing,
        some list without checking the key, and a key can list models it may
        not call. This uses the same routing, reasoning choice, and output
        limit a run would, without the profile's failover chain.
        """
        from src.services.llm.base import LLMMessage
        from src.services.llm.provider_errors import describe_provider_error
        from src.services.llm.pydantic_client import PydanticAIClient
        from src.services.provider_catalog_service import ProviderTestResult

        profile = await self.get_profile(profile_id)
        try:
            config = await self._config_for_profile(profile)
            async with asyncio.timeout(PROFILE_VERIFY_TIMEOUT_SECONDS):
                response = await PydanticAIClient(config).complete(
                    [LLMMessage(role="user", content="Reply with the word OK.")]
                )
        except TimeoutError:
            return ProviderTestResult(
                False,
                f"The provider did not answer within {PROFILE_VERIFY_TIMEOUT_SECONDS} seconds.",
            )
        except Exception as error:
            logger.warning(
                "ai_model_profile_verify_failed",
                extra={
                    "profile_id": str(profile.id),
                    "model": profile.model,
                    "error_type": type(error).__name__,
                    "error": str(error)[:1000],
                },
            )
            return ProviderTestResult(False, describe_provider_error(error))
        warnings = []
        if not response.input_tokens or not response.output_tokens:
            warnings.append(
                "Token usage was unavailable or incomplete for this test. "
                "Usage totals and cost estimates may be incomplete, and token budgets "
                "may not be fully enforced. You can still use this model."
            )
        return ProviderTestResult(True, "The model answered a test request.", warnings=warnings)

    async def list_models(self, connection_id: UUID) -> list[LLMModelInfo] | None:
        """Catalog models for a catalog-linked connection, else the live list.

        Only custom endpoints the catalog does not know are asked for their
        ``/models``; the catalog carries context limits, prices, and
        reasoning choices those listings lack.
        """
        connection = await self.get_connection(connection_id)
        entry = (await get_model_catalog(self.session)).provider(
            connection.catalog_provider_id
        )
        if entry is not None:
            # Community models on an API Bifrost cannot call are left out.
            return sorted(
                (
                    catalog_model_info(model)
                    for model in entry.models.values()
                    if entry.is_native or entry.route(model) is not None
                ),
                key=lambda model: model.display_name.lower(),
            )
        result = await self.test_saved_connection(connection_id)
        if not result.success:
            return None
        return [
            LLMModelInfo(
                id=model.id,
                display_name=model.display_name,
                output_modalities=model.output_modalities,
            )
            for model in result.models or []
        ]

    async def _catalog_route(
        self, connection: AIProviderConnection, model: str
    ) -> ModelRoute | None:
        """Catalog routing for a community provider's model, if known.

        Native providers keep their own adapters; models the catalog does not
        list keep the connection's adapter as before.
        """
        entry = (await get_model_catalog(self.session)).provider(
            connection.catalog_provider_id
        )
        if entry is None or entry.is_native:
            return None
        catalog_model = entry.models.get(model)
        return entry.route(catalog_model) if catalog_model else None

    async def catalog_model_for(self, profile: AIModelProfile) -> CatalogModel | None:
        catalog = await get_model_catalog(self.session)
        return catalog.model(profile.connection.catalog_provider_id, profile.model)

    async def _validate_reasoning_effort(
        self, connection: AIProviderConnection, model: str, reasoning_effort: str | None
    ) -> None:
        if reasoning_effort is None:
            return
        entry = (await get_model_catalog(self.session)).model(
            connection.catalog_provider_id, model
        )
        choices = entry.reasoning_choices if entry else []
        if reasoning_effort not in choices:
            raise ValueError(
                f"'{model}' does not accept reasoning '{reasoning_effort}'"
                + (f"; choose one of {', '.join(choices)}" if choices else
                   "; the catalog lists no reasoning control for it")
            )

    def embedding_request_protocol(
        self,
        connection: AIProviderConnection,
        model: str,
        override: EmbeddingProtocol | None,
        existing: AIEmbeddingConfig | None,
    ) -> EmbeddingProtocol:
        if override is not None:
            return override
        if existing and existing.connection_id == connection.id and existing.model == model:
            return cast(EmbeddingProtocol, existing.protocol)
        if connection.catalog_provider_id == "cohere":
            return "cohere"
        endpoint = urlsplit(connection.endpoint or "")
        path = endpoint.path.rstrip("/")
        if path == "/providers/cohere/v2" or (
            path == "/v2" and endpoint.hostname in {"api.cohere.com", "api.cohere.ai"}
        ):
            return "cohere"
        return "openai"

    async def lock_embedding_configuration(self) -> None:
        """Serialize embedding configuration changes and reindex admission."""
        from src.models.orm.platform_jobs import PlatformJob
        from src.services.platform_jobs import ACTIVE_PLATFORM_JOB_STATUSES

        await self.session.execute(
            select(func.pg_advisory_xact_lock(func.hashtext("embedding.reindex")))
        )
        active = await self.session.scalar(
            select(PlatformJob.id)
            .where(
                PlatformJob.job_type == "embedding.reindex",
                PlatformJob.status.in_(ACTIVE_PLATFORM_JOB_STATUSES),
            )
            .limit(1)
        )
        if active is not None:
            raise ValueError("Embeddings are being reindexed. Try again when the reindex finishes.")

    async def get_embedding_config_row(self) -> AIEmbeddingConfig | None:
        return (
            (
                await self.session.execute(
                    select(AIEmbeddingConfig)
                    .options(joinedload(AIEmbeddingConfig.connection))
                    .execution_options(populate_existing=True)
                    .where(AIEmbeddingConfig.key == "default")
                )
            )
            .unique()
            .scalars()
            .first()
        )

    async def set_embedding_config(
        self,
        *,
        connection_id: UUID,
        model: str,
        dimensions: int,
        protocol: EmbeddingProtocol = "openai",
    ) -> AIEmbeddingConfig:
        trimmed_model = model.strip()
        if not trimmed_model:
            raise ValueError("Embedding model id is required")
        if dimensions < 1:
            raise ValueError("Embedding dimensions must be positive")
        await self.get_connection(connection_id)
        config = await self.session.get(AIEmbeddingConfig, "default")
        if config:
            config.connection_id = connection_id
            config.model = trimmed_model
            config.dimensions = dimensions
            config.protocol = protocol
            config.updated_at = datetime.now(timezone.utc)
        else:
            config = AIEmbeddingConfig(
                key="default",
                connection_id=connection_id,
                model=trimmed_model,
                dimensions=dimensions,
                protocol=protocol,
            )
            self.session.add(config)
        await self.session.flush()
        return await self.get_embedding_config_row() or config

    async def delete_embedding_config(self) -> bool:
        config = await self.session.get(AIEmbeddingConfig, "default")
        if not config:
            return False
        await self.session.delete(config)
        await self.session.flush()
        return True

    async def resolve_embedding_config(self) -> EmbeddingConfig:
        config = await self.get_embedding_config_row()
        if not config:
            raise ValueError(
                "No embedding configuration found. "
                "Please configure embedding settings in System Settings > AI Configuration."
            )
        return self.embedding_client_config(
            config.connection,
            config.model,
            cast(EmbeddingProtocol, config.protocol),
            dimensions=config.dimensions,
        )

    async def _failover_dependents(self, profile_id: UUID) -> list[str]:
        """Return names of profiles that fail over to the given profile."""
        rows = (
            await self.session.execute(
                select(AIModelProfile.name).where(
                    AIModelProfile.failover_profile_id == profile_id
                )
            )
        ).all()
        return [row[0] for row in rows]

    async def _profile_has_any_assignment(self, profile_id: UUID) -> bool:
        return bool(
            (
                await self.session.execute(
                    select(AIModelAssignment.assignment_key)
                    .where(AIModelAssignment.profile_id == profile_id)
                    .limit(1)
                )
            ).first()
        )

    async def _profile_has_assignment(
        self, profile_id: UUID, assignment_key: AIModelAssignmentKey
    ) -> bool:
        return bool(
            (
                await self.session.execute(
                    select(AIModelAssignment.assignment_key).where(
                        AIModelAssignment.profile_id == profile_id,
                        AIModelAssignment.assignment_key == assignment_key,
                    )
                )
            ).first()
        )
