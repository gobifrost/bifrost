"""
Import restrictions applied to real import statements in workspace files.

`tests/unit/services/test_import_restrictor.py` covers the restrictor's rules
with a stubbed caller. These tests run actual imports, so they also prove that
the caller is found on the stack.
"""

import importlib
import sys
from types import ModuleType

import pytest

from src.services.execution.import_restrictor import (
    install_import_restrictions,
    remove_import_restrictions,
)

INTERNAL_MODULE = "src.services.execution.queue_tracker"
PUBLIC_MODULES = [
    "src.sdk.context",
    "src.sdk.decorators",
    "src.sdk.error_handling",
    "src.sdk.errors",
]


@pytest.fixture(autouse=True)
def cleanup_meta_path():
    yield
    remove_import_restrictions()


@pytest.fixture
def import_from_file(tmp_path, monkeypatch):
    """Import `module` from a new file in `directory`, past the module cache."""
    created: list[str] = []

    def run(directory: str, module: str) -> ModuleType:
        source_dir = tmp_path / directory
        source_dir.mkdir(exist_ok=True)
        name = f"imports_from_{directory}"
        created.append(name)
        (source_dir / f"{name}.py").write_text(f"import {module} as imported\n")
        monkeypatch.syspath_prepend(str(source_dir))

        # A cached module never reaches the import hook. Restoring both the
        # cache entry and the parent's attribute leaves other tests unaffected.
        original = importlib.import_module(module)
        parent_name, _, child = module.rpartition(".")
        monkeypatch.setattr(sys.modules[parent_name], child, original)
        monkeypatch.delitem(sys.modules, module)
        install_import_restrictions(
            [str(tmp_path / "home"), str(tmp_path / "platform")],
            home_path=str(tmp_path / "home"),
        )
        return importlib.import_module(name)

    yield run
    for name in created:
        sys.modules.pop(name, None)


def test_home_file_cannot_import_an_engine_module(import_from_file):
    with pytest.raises(ImportError) as exc_info:
        import_from_file("home", INTERNAL_MODULE)

    message = str(exc_info.value)
    assert f"cannot import '{INTERNAL_MODULE}'" in message
    assert "from bifrost import" in message, "the error must point to the public SDK"
    assert "imports_from_home.py" in message, "the error must name the offending file"


@pytest.mark.parametrize("module", PUBLIC_MODULES)
def test_home_file_can_import_a_public_module(import_from_file, module):
    assert import_from_file("home", module).imported.__name__ == module


@pytest.mark.parametrize("directory", ["platform", "engine"])
def test_code_outside_home_can_import_an_engine_module(import_from_file, directory):
    assert import_from_file(directory, INTERNAL_MODULE).imported.__name__ == INTERNAL_MODULE
