import importlib.util
from pathlib import Path
from unittest.mock import patch


def _isolated_version():
    """Exercise a fresh cache without replacing live consumers' module identity."""
    path = Path(__file__).resolve().parents[2] / "shared" / "version.py"
    spec = importlib.util.spec_from_file_location("version_under_test", path)
    assert spec is not None and spec.loader is not None
    version = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(version)
    return version


def test_get_version_from_env(monkeypatch):
    monkeypatch.setenv("BIFROST_VERSION", "2.1.0-dev.5+abc1234")
    v = _isolated_version()
    assert v.get_version() == "2.1.0-dev.5+abc1234"


def test_get_version_unknown_when_no_env_and_no_git(monkeypatch):
    monkeypatch.delenv("BIFROST_VERSION", raising=False)
    with patch("subprocess.check_output", side_effect=FileNotFoundError):
        v = _isolated_version()
        assert v.get_version() == "unknown"


def test_get_version_git_fallback(monkeypatch):
    monkeypatch.delenv("BIFROST_VERSION", raising=False)
    with patch("subprocess.check_output", return_value="v2.0.0-12-gabc1234\n"):
        v = _isolated_version()
        assert v.get_version() == "v2.0.0-12-gabc1234"


def test_get_version_accepts_semver_dev_format(monkeypatch):
    """Regression: the new CI format `<X>.<Y>.<Z>-dev.<N>` must round-trip
    through BIFROST_VERSION unchanged."""
    monkeypatch.setenv("BIFROST_VERSION", "0.8.1-dev.47")
    v = _isolated_version()
    assert v.get_version() == "0.8.1-dev.47"


def test_min_cli_version_is_release_floor():
    import shared.version as version

    assert version.MIN_CLI_VERSION == "1.4.2"


def test_version_fixture_preserves_live_consumer_build_identity(monkeypatch):
    import sys
    import shared.version as live
    from src.worker.remote import launcher

    module = sys.modules["shared.version"]
    getter = launcher.get_version
    before = getter()
    monkeypatch.setenv("BIFROST_VERSION", "fixture-build-only")
    probe = _isolated_version()
    assert probe.get_version() == "fixture-build-only"
    assert sys.modules["shared.version"] is module
    assert live is module
    assert launcher.get_version is getter
    assert getter() == before
