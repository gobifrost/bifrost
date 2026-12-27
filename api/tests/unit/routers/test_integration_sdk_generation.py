"""SDK generation runs off the event loop."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from src.routers import integrations


async def test_the_api_keeps_serving_while_a_spec_downloads(monkeypatch):
    other_request_served = threading.Event()

    def download_and_generate(**_):
        assert other_request_served.wait(timeout=5), "the event loop was blocked"
        return SimpleNamespace(
            module_name="example_api", class_name="ExampleApi", code="", endpoint_count=1, schema_count=0,
        )

    repo = MagicMock(
        get_integration_by_id=AsyncMock(return_value=SimpleNamespace(name="Example")),
        update_integration=AsyncMock(),
    )
    monkeypatch.setattr(integrations, "_global_definition_writer", AsyncMock())
    monkeypatch.setattr(integrations, "IntegrationsRepository", lambda _: repo)
    monkeypatch.setattr("src.services.sdk_generator.generate_sdk_from_url", download_and_generate)
    monkeypatch.setattr(
        "src.services.file_storage.FileStorageService", lambda _: MagicMock(write_file=AsyncMock()),
    )

    generation = asyncio.create_task(integrations.generate_sdk(
        uuid4(),
        integrations.GenerateSDKRequest(spec_url="https://example.com/openapi.json", auth_type="bearer"),
        MagicMock(),
        MagicMock(user_id=uuid4()),
    ))
    await asyncio.sleep(0)
    asyncio.get_running_loop().call_soon(other_request_served.set)

    assert (await generation).module_name == "example_api"
