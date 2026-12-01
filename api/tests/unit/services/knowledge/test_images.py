from io import BytesIO
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from shared.knowledge_images import (
    VISION_UNAVAILABLE,
    KnowledgeImage,
    KnowledgeVisionUnavailable,
    describe_images,
    referenced_images,
)
from src.models.contracts.artifacts import ModelCapabilities
from src.services.llm.base import LLMResponse


@pytest.fixture
def screenshot():
    data = BytesIO()
    Image.new("RGB", (10, 10)).save(data, format="PNG")
    return KnowledgeImage("settings.png", "image/png", data.getvalue())


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [False, True])
async def test_missing_image_capability_has_documented_error(monkeypatch, screenshot, configured):
    resolve = AsyncMock()
    if configured:
        resolve.return_value = (None, Mock(), ModelCapabilities(image_input=False))
    else:
        resolve.side_effect = ValueError("Chat model assignment is missing")
    monkeypatch.setattr("shared.knowledge_images.AIModelService.resolve_chat_profile", resolve)

    with pytest.raises(KnowledgeVisionUnavailable, match=VISION_UNAVAILABLE):
        await describe_images(Mock(), {"settings": screenshot}, {})


@pytest.mark.asyncio
async def test_same_image_is_described_once_and_cached_by_digest(monkeypatch, screenshot):
    monkeypatch.setattr(
        "shared.knowledge_images.AIModelService.resolve_chat_profile",
        AsyncMock(return_value=(None, Mock(), ModelCapabilities(image_input=True))),
    )
    complete = AsyncMock(return_value=LLMResponse(content="Require device encryption is on."))
    monkeypatch.setattr("src.services.llm.pydantic_client.PydanticAIClient.complete", complete)

    descriptions = await describe_images(
        Mock(), {"first": screenshot, "second": screenshot}, {}
    )
    cached = await describe_images(
        Mock(), {"renamed": screenshot}, {screenshot.digest: descriptions["first"]}
    )

    expected = "Require device encryption is on."
    assert descriptions == {"first": expected, "second": expected}
    assert cached == {"renamed": expected}
    assert complete.call_args.args[0][0].input_files[0].data == screenshot.content
    complete.assert_awaited_once()


@pytest.mark.asyncio
async def test_rejects_media_type_mismatch_before_resolving_provider(monkeypatch, screenshot):
    resolve = AsyncMock()
    monkeypatch.setattr("shared.knowledge_images.AIModelService.resolve_chat_profile", resolve)
    wrong_type = KnowledgeImage(screenshot.filename, "image/jpeg", screenshot.content)

    with pytest.raises(ValueError, match="does not match a supported media type"):
        await describe_images(Mock(), {"settings": wrong_type}, {})
    resolve.assert_not_awaited()


def test_finds_valid_attachment_after_an_unclosed_image_label():
    content = "![Unclosed [label](attachment:unmatched) ![Settings](attachment:settings)"
    assert referenced_images(content) == {"settings"}
