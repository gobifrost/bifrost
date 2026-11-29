"""Provider-neutral Pydantic AI model construction.

Provider SDK imports stay inside the selected branch. This preserves the worker and
scheduler import boundary while giving every agent surface one model abstraction.
"""

from dataclasses import replace
from decimal import Decimal, InvalidOperation

from pydantic_ai.models import Model, infer_model
from pydantic_ai.usage import RequestUsage

from src.services.agent_runtime.retry_transport import get_ai_retry_http_client
from src.services.llm.base import LLMConfig, is_deepseek_family, request_max_tokens
from src.services.model_catalog import NATIVE_PROVIDER_KINDS
from src.services.model_pricing import is_openrouter_endpoint
from src.services.opencode_go import (
    is_opencode_go_endpoint,
    opencode_go_extra_headers,
    opencode_go_wire_api,
)


def provider_name_for_config(config: LLMConfig) -> str:
    """Return the provider that actually served and billed the request.

    Community catalog providers bill under their models.dev id, since they
    share an adapter (and so a wire-level provider name) with others.
    """

    if config.catalog_provider_id == "opencode-go":
        return "opencode_go"
    if (
        config.catalog_provider_id
        and config.catalog_provider_id not in NATIVE_PROVIDER_KINDS
    ):
        return config.catalog_provider_id
    if is_openrouter_endpoint(config.endpoint):
        return "openrouter"
    if is_opencode_go_endpoint(config.endpoint):
        return "opencode_go"
    return config.provider


def agent_model_settings(
    config: LLMConfig,
    *,
    max_tokens: int | None,
    session_id: str,
    agent_kind: str | None = None,
) -> dict[str, object]:
    """Build per-run settings, including OpenRouter sticky cache routing and
    OpenCode Go request identity.

    ``max_tokens`` is the explicit agent override (Agent.llm_max_tokens); the
    profile default travels on ``config.default_max_tokens`` — see
    ``request_max_tokens``. ``agent_kind`` is accepted for backward
    compatibility but ignored (no generic per-kind fallbacks).
    """

    settings: dict[str, object] = {}
    resolved_max_tokens = request_max_tokens(config, max_tokens, agent_kind=agent_kind)
    if resolved_max_tokens is not None:
        settings["max_tokens"] = resolved_max_tokens
    if is_openrouter_endpoint(config.endpoint):
        settings["extra_body"] = {"session_id": session_id[:256]}
    opencode_go = (
        is_opencode_go_endpoint(config.endpoint)
        or config.catalog_provider_id == "opencode-go"
    )
    if opencode_go:
        settings["extra_headers"] = opencode_go_extra_headers(session_id)
    if (
        config.provider == "openai"
        and not is_openrouter_endpoint(config.endpoint)
        and not opencode_go
    ):
        settings["openai_store"] = False
    elif config.provider == "anthropic":
        settings.update(
            anthropic_prompt_cache_settings(config.anthropic_prompt_cache_supported)
        )
    settings.update(reasoning_settings(config, max_tokens=resolved_max_tokens))
    return settings


# Anthropic's documented minimum thinking budget, and the budget Pydantic AI
# uses for a plain "on".
_ANTHROPIC_MIN_THINKING_BUDGET = 1024
_ANTHROPIC_DEFAULT_THINKING_BUDGET = 10_000


def reasoning_settings(
    config: LLMConfig, *, max_tokens: int | None
) -> dict[str, object]:
    """Translate a profile's reasoning choice into this adapter's setting.

    Effort levels come from the model's catalog entry and are sent verbatim
    through the adapter's own field, because Pydantic AI's unified
    ``thinking`` setting rounds some levels (for example ``xhigh`` becomes
    ``high`` on OpenRouter). "on"/"off" use the unified setting, which each
    adapter maps to its provider's toggle or default budget; for Anthropic
    with an output cap, "on" sizes the budget to fit under the cap.
    """

    choice = config.reasoning_effort
    if choice is None:
        return {}
    if choice == "on" and config.provider == "anthropic" and max_tokens is not None:
        # Anthropic rejects a thinking budget that is not below max_tokens, so
        # a capped profile gets the largest budget that fits under its cap.
        budget = max(
            _ANTHROPIC_MIN_THINKING_BUDGET,
            min(_ANTHROPIC_DEFAULT_THINKING_BUDGET, max_tokens - 1),
        )
        return {"anthropic_thinking": {"type": "enabled", "budget_tokens": budget}}
    if choice in ("on", "off"):
        return {"thinking": choice == "on"}
    if is_openrouter_endpoint(config.endpoint):
        return {"openrouter_reasoning": {"effort": choice}}
    if config.provider == "anthropic":
        return {"anthropic_effort": choice}
    if config.provider == "google":
        return {"thinking": choice}
    return {"openai_reasoning_effort": choice}


def agent_model_settings_for_chain(
    configs: list[LLMConfig],
    *,
    max_tokens: int | None,
    session_id: str,
    agent_kind: str | None = None,
) -> list[dict[str, object]]:
    """Build per-candidate settings aligned with a failover chain.

    The explicit per-agent override applies to the primary only: a token cap
    tuned for one provider may be invalid on another. Fallbacks resolve from
    their own profile defaults.
    """
    return [
        agent_model_settings(
            config,
            max_tokens=max_tokens if index == 0 else None,
            session_id=session_id,
            agent_kind=agent_kind,
        )
        for index, config in enumerate(configs)
    ]


def anthropic_prompt_cache_settings(
    supported: bool | None = None,
) -> dict[str, object]:
    """Anthropic prompt-cache breakpoints for agent and client requests.

    Agent requests re-send the same system prompt and tool definitions on every
    round, and multi-turn chats re-send the growing history. Without
    ``cache_control`` Anthropic bills and prefills all of it each time. Explicit
    breakpoints on the instructions and the last tool definition, plus the
    automatic moving breakpoint on the latest message, cache the stable prefix
    (roughly 90% cheaper on reads, and noticeably lower time-to-first-token).
    """
    if supported is False:
        return {}
    return {
        "anthropic_cache": True,
        "anthropic_cache_instructions": True,
        "anthropic_cache_tool_definitions": True,
    }


def _openrouter_usage(response: object, fallback: RequestUsage) -> RequestUsage:
    """Map counts OpenRouter returned even when Pydantic's price lookup misses."""

    provider_usage = getattr(response, "usage", None)
    if provider_usage is None:
        return fallback

    prompt_details = getattr(provider_usage, "prompt_tokens_details", None)
    cached_tokens = getattr(prompt_details, "cached_tokens", 0) or 0
    return RequestUsage(
        input_tokens=provider_usage.prompt_tokens,
        output_tokens=provider_usage.completion_tokens,
        cache_read_tokens=cached_tokens,
        cache_write_tokens=fallback.cache_write_tokens,
        input_audio_tokens=fallback.input_audio_tokens,
        cache_audio_read_tokens=fallback.cache_audio_read_tokens,
        output_audio_tokens=fallback.output_audio_tokens,
        details=fallback.details,
    )


def _openrouter_cost(response: object) -> Decimal | None:
    """Extract exact OpenRouter cost from completion or streamed usage."""

    provider_usage = getattr(response, "usage", None)
    raw = getattr(provider_usage, "cost", None)
    if raw is None:
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        return None


def create_agent_model(config: LLMConfig, *, model: str | None = None) -> Model:
    """Build the configured Pydantic AI model.

    Bifrost's public configuration remains provider-neutral. Known compatible
    services use their native Pydantic adapter internally so provider-specific
    response metadata, especially usage accounting, is preserved. Other custom
    OpenAI-compatible endpoints continue through the generic Chat Completions
    adapter.
    """

    model_name = model or config.model
    model_override = model_name != config.model
    if model_override:
        # One request cannot inherit or change another model's learned state.
        config = replace(config, anthropic_prompt_cache_supported=None, model_profile_id=None)

    if config.provider == "openai":
        if is_openrouter_endpoint(config.endpoint):
            from openai import AsyncOpenAI
            from pydantic_ai.models.openrouter import (
                OpenRouterModel,
                OpenRouterStreamedResponse,
            )
            from pydantic_ai.providers.openrouter import OpenRouterProvider

            class BifrostOpenRouterStreamedResponse(OpenRouterStreamedResponse):
                def _map_usage(self, response: object) -> RequestUsage:
                    if (cost := _openrouter_cost(response)) is not None:
                        self.provider_details = {
                            **(self.provider_details or {}),
                            "cost": cost,
                        }
                    return _openrouter_usage(
                        response,
                        super()._map_usage(response),  # type: ignore[arg-type]
                    )

            class BifrostOpenRouterModel(OpenRouterModel):
                def _map_usage(self, response: object) -> RequestUsage:
                    return _openrouter_usage(response, super()._map_usage(response))  # type: ignore[arg-type]

                @property
                def _streamed_response_cls(self):
                    return BifrostOpenRouterStreamedResponse

            settings: dict[str, object] = {"openrouter_usage": {"include": True}}
            if model_name.startswith("anthropic/"):
                settings.update(
                    {
                        "openrouter_cache_instructions": True,
                        "openrouter_cache_messages": True,
                        "openrouter_cache_tool_definitions": True,
                    }
                )
            elif model_name.startswith("google/"):
                settings.update(
                    {
                        "openrouter_cache_instructions": True,
                        "openrouter_cache_messages": True,
                    }
                )
            client = AsyncOpenAI(
                api_key=config.api_key,
                base_url=config.endpoint or "https://openrouter.ai/api/v1",
                http_client=get_ai_retry_http_client(),
                max_retries=0,
            )
            return BifrostOpenRouterModel(
                model_name,
                provider=OpenRouterProvider(openai_client=client),
                settings=settings,
            )

        from openai import AsyncOpenAI
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider

        client = AsyncOpenAI(
            api_key=config.api_key,
            base_url=config.endpoint,
            http_client=get_ai_retry_http_client(),
            max_retries=0,
        )
        provider = OpenAIProvider(openai_client=client)
        # Match the family guard against the actually-requested model, which
        # may be an override rather than the profile's configured model.
        effective_config = (
            config if model_name == config.model else replace(config, model=model_name)
        )
        deepseek_direct = is_deepseek_family(
            effective_config
        ) and not is_openrouter_endpoint(config.endpoint)
        opencode_go_chat = is_opencode_go_endpoint(
            config.endpoint
        ) and opencode_go_wire_api(model_name) == "chat_completions"
        if (
            config.openai_transport == "chat_completions"
            or deepseek_direct
            or opencode_go_chat
        ):
            # DeepSeek exposes Chat Completions only: force the chat adapter
            # even when transport auto-detection picked (or would pick) the
            # Responses API, and force the legacy plain ``max_tokens`` wire
            # field. Pydantic AI maps generic ``max_tokens`` to
            # ``max_completion_tokens`` on OpenAI-family paths, which DeepSeek
            # rejects — the OpenRouter gateway already forces ``max_tokens``
            # via its provider profile; direct DeepSeek needs the same here.
            # OpenCode Go likewise serves most of its curated coding models
            # through Chat Completions; its Grok/GPT Luna/Muse Spark entries
            # use the Responses API instead.
            #
            # DeepSeek also gets no per-tool ``strict`` flags. Pydantic AI
            # marks a function tool strict when its schema happens to be
            # strict-compatible, so an agent's tools arrive as a mix, and
            # DeepSeek deployments (Microsoft Foundry's DeepSeek-V4-Pro and
            # DeepSeek-V4.1-Flash-1017, verified 2026-11-28) reject the whole
            # request: "Cannot use strict tool with non-strict tool in the
            # same request". Arguments are validated against the schema on
            # our side either way.
            if deepseek_direct:
                from pydantic_ai.profiles import ModelProfile

                return OpenAIChatModel(
                    model_name,
                    provider=provider,
                    profile=ModelProfile(
                        openai_chat_supports_max_completion_tokens=False,
                        openai_supports_strict_tool_definition=False,
                    ),
                )
            return OpenAIChatModel(model_name, provider=provider)
        return infer_model(
            f"openai:{model_name}",
            provider_factory=lambda _provider_name: provider,
        )

    if config.provider == "anthropic":
        from anthropic import AsyncAnthropic
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider
        from src.services.anthropic_prompt_cache import (
            ANTHROPIC_CACHE_SETTING_KEYS,
            request_with_prompt_cache_fallback,
        )

        class BifrostAnthropicModel(AnthropicModel):
            async def _messages_create(
                self,
                messages,
                stream,
                model_settings,
                model_request_parameters,
                *,
                compaction=None,
                thread_record=None,
            ):
                parent_create = super()._messages_create

                async def send(settings: dict[str, object]):
                    return await parent_create(
                        messages,
                        stream,
                        settings,  # type: ignore[arg-type]
                        model_request_parameters,
                        compaction=compaction,
                        thread_record=thread_record,
                    )

                settings = dict(model_settings)
                if model_override and not (ANTHROPIC_CACHE_SETTING_KEYS & settings.keys()):
                    settings.update(anthropic_prompt_cache_settings())
                return await request_with_prompt_cache_fallback(send, settings, config)

        client = AsyncAnthropic(
            api_key=config.api_key,
            base_url=config.endpoint,
            http_client=get_ai_retry_http_client(),
            max_retries=0,
        )
        provider = AnthropicProvider(anthropic_client=client)
        return BifrostAnthropicModel(model_name, provider=provider)

    if config.provider == "google":
        from pydantic_ai.models.google import GoogleModel
        from pydantic_ai.providers.google import GoogleProvider

        provider = GoogleProvider(
            api_key=config.api_key,
            base_url=config.endpoint,
            http_client=get_ai_retry_http_client(),
        )
        return GoogleModel(model_name, provider=provider)

    raise ValueError(f"Unknown LLM provider: {config.provider}")
