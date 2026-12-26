"""Portable Solution SDK metadata discovery and descriptor validation."""

from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import uuid4

import pytest

from bifrost.solution_descriptor import load_descriptor
from bifrost.solution_sdk_metadata import build_sdk_metadata
from src.models.contracts.solutions import Solution as SolutionDTO
from src.models.orm.solutions import Solution


def _descriptor(tmp_path: Path, text: str) -> Path:
    (tmp_path / "bifrost.solution.yaml").write_text(text, encoding="utf-8")
    return tmp_path


def test_descriptor_defaults_module_name_from_normalized_slug(tmp_path: Path) -> None:
    descriptor = load_descriptor(_descriptor(tmp_path, "slug: ACME-Records\nname: ACME Records\n"))

    assert descriptor.module_name == "acme_records"


def test_descriptor_prefixes_a_digit_leading_slug_module_name(tmp_path: Path) -> None:
    descriptor = load_descriptor(_descriptor(tmp_path, "slug: 2027-records\nname: Records\n"))

    assert descriptor.module_name == "solution_2027_records"


def test_descriptor_rejects_non_importable_sdk_export_path(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="exports"):
        load_descriptor(
            _descriptor(
                tmp_path,
                "slug: records\nname: Records\nexports:\n  records: ../records.py\n",
            )
        )


def test_sdk_metadata_discovers_only_exported_async_functions() -> None:
    source = '''\
@export(sensitive=("name",))
async def create_record(name: str, count: int = 1) -> dict[str, str]:
    """Create a record."""

@export
def synchronous_helper() -> None:
    """Must not become an SDK export."""

async def private_helper() -> None:
    pass
'''
    metadata, hashes = build_sdk_metadata(
        module_name="records",
        exports={"records": "modules/api/records.py"},
        python_files={"modules/api/records.py": source},
    )

    assert metadata == {
        "records": {
            "create_record": {
                "path": "modules/api/records.py",
                "signature": "(name: str, count: int=...) -> dict[str, str]",
                "description": "Create a record.",
                "sensitive": ["name"],
            }
        }
    }
    assert hashes == {
        "modules/api/records.py": hashlib.sha256(source.encode("utf-8")).hexdigest()
    }


def test_sdk_metadata_rejects_duplicate_export_names() -> None:
    with pytest.raises(ValueError, match="duplicate exported function"):
        build_sdk_metadata(
            module_name="records",
            exports={"records": "modules/api/records.py"},
            python_files={
                "modules/api/records.py": """
@export
async def upsert():
    pass

@export
async def upsert():
    pass
""",
            },
        )


async def test_solution_api_exposes_exports_but_not_source_hashes(db_session) -> None:
    solution = Solution(
        id=uuid4(),
        slug="records",
        name="Records",
        module_name="records",
        sdk_exports={"records": {"upsert": {"path": "modules/api/records.py"}}},
        sdk_source_hashes={"modules/private.py": "private-hash"},
    )

    db_session.add(solution)
    await db_session.flush()
    payload = SolutionDTO.model_validate(solution).model_dump()

    assert payload["sdk_exports"] == solution.sdk_exports
    assert "sdk_source_hashes" not in payload


def test_no_default_values_published_and_sensitive_names_must_exist():
    def discover(parameter):
        return build_sdk_metadata(
            module_name="docs", exports={"records": "records.py"},
            python_files={"records.py": f"""@export(sensitive=("{parameter}",))
async def escrow(*, password: str = "never-publish"):
    pass
"""},
        )[0]

    assert "never-publish" not in str(discover("password"))
    with pytest.raises(ValueError, match="unknown sensitive"):
        discover("typo")
