"""The commit list asks GitHub for the repository named in the saved URL."""
import pytest

from src.routers.github import _extract_repo_from_url


@pytest.mark.parametrize("repository", ["acme/widget", "acme/api", "acme/reporting", "acme/site.github.io"])
@pytest.mark.parametrize("suffix", ["", ".git"])
def test_repository_name_loses_only_the_git_suffix(repository: str, suffix: str) -> None:
    assert _extract_repo_from_url(f"https://github.com/{repository}{suffix}") == repository
