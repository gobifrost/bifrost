from __future__ import annotations

from bifrost.commands.solution import render_solution_sdk_stub


def test_render_solution_sdk_stub_preserves_exported_async_signatures() -> None:
    stub = render_solution_sdk_stub(
        {
            "records": {
                "upsert": {
                    "path": "modules/bifrost_docs.py",
                    "signature": "(records: list) -> dict",
                    "description": "Create or update a documentation record.",
                }
            }
        }
    )

    assert "class _Records:" in stub
    assert "async def upsert(self, records: list) -> dict: ..." in stub
    assert "records: _Records" in stub
