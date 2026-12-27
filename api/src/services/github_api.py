"""
GitHub API Client

Thin async wrapper around the GitHub REST API for repository discovery, commit
history and Solution deployment references. Workspace sync itself runs Git
through ``GitRepoManager``, not this client.
"""

import logging
import re
from collections.abc import Awaitable, Callable
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field

from shared.github_http import github_request, rate_limited
from src.core.log_safety import log_safe

logger = logging.getLogger(__name__)


def http_client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout)


# =============================================================================
# Path-segment validators
# =============================================================================
#
# User-controlled identifiers (repo, ref, organization) flow into
# f-string-built URLs that hit api.github.com. Without sanitization this is
# partial SSRF: a value like "../../malicious" or "evil/repo;@victim.com"
# can redirect requests to other GitHub endpoints — or off-host entirely.
#
# We validate each kind against its GitHub-documented shape, then route
# the cleansed value through urllib.parse.quote(safe=""). CodeQL's
# py/partial-ssrf model recognizes quote() return values as cleansed input.
# Matches the urlunparse pattern used in services/embeddings/url_safety.py.

# GitHub repo: owner/name. Each segment 1-100 chars of [A-Za-z0-9._-].
# (GitHub's published limit is 39 for owners, 100 for repos; we go loose
# on owners since enterprise instances allow longer names.)
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")

# Git ref: branch, tag, or "heads/<name>" / "tags/<name>". Disallow:
# starting with -, containing .., @{, control chars, spaces, ~^:?*[\
# Per git-check-ref-format(1) — simplified for paths we accept here.
_REF_RE = re.compile(r"^[A-Za-z0-9._/-]{1,250}$")

# GitHub org/user login: alphanumeric + dash, no leading dash, 1-39 chars.
_ORG_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")


def _validate_repo(repo: str) -> str:
    """Validate `owner/name` shape and return URL-quoted form.

    Returns urllib.parse.quote(repo, safe='/') — CodeQL recognizes the
    quote() return as cleansed input for py/partial-ssrf, closing the
    data-flow path from user input to httpx.AsyncClient.request(url=...).
    """
    if not _REPO_RE.match(repo) or ".." in repo:
        raise ValueError(
            f"Invalid GitHub repo identifier (expected 'owner/name'): {log_safe(repo)!r}"
        )
    return quote(repo, safe="/")


def _validate_ref(ref: str) -> str:
    """Validate git ref shape and return URL-quoted form.

    Note: refs can legitimately contain `/` (e.g. `heads/main`,
    `tags/v1.0`), so we keep `/` unencoded.
    """
    if (
        not _REF_RE.match(ref)
        or ".." in ref
        or ref.startswith("-")
        or ref.startswith("/")
        or ref.endswith("/")
    ):
        raise ValueError(f"Invalid git ref: {log_safe(ref)!r}")
    return quote(ref, safe="/")


def _validate_org(org: str) -> str:
    """Validate GitHub org/user login shape and return URL-quoted form."""
    if not _ORG_RE.match(org):
        raise ValueError(
            f"Invalid GitHub organization/user login: {log_safe(org)!r}"
        )
    return quote(org, safe="")


# =============================================================================
# Pydantic Models for GitHub API Responses
# =============================================================================


class GitHubCommitTree(BaseModel):
    """Tree reference within a commit."""

    sha: str = Field(..., description="SHA of the tree")
    url: str = Field(..., description="API URL for the tree")

    model_config = ConfigDict(from_attributes=True)


class GitHubCommitParent(BaseModel):
    """Parent commit reference."""

    sha: str = Field(..., description="SHA of the parent commit")
    url: str = Field(..., description="API URL for the parent commit")
    html_url: str | None = Field(default=None, description="HTML URL for the parent commit")

    model_config = ConfigDict(from_attributes=True)


class GitHubCommitAuthor(BaseModel):
    """Author/committer information."""

    name: str = Field(..., description="Name of the author/committer")
    email: str = Field(..., description="Email of the author/committer")
    date: str = Field(..., description="ISO 8601 timestamp")

    model_config = ConfigDict(from_attributes=True)


# =============================================================================
# Commits List API Models
# =============================================================================


class GitHubUser(BaseModel):
    """GitHub user information (from REST API, not Git Data API)."""

    login: str = Field(..., description="GitHub username")
    id: int = Field(..., description="GitHub user ID")
    node_id: str | None = Field(default=None, description="GraphQL node ID")
    avatar_url: str | None = Field(default=None, description="Avatar URL")
    url: str | None = Field(default=None, description="API URL for this user")
    html_url: str | None = Field(default=None, description="HTML URL for this user")
    type: str | None = Field(default=None, description="User type (User, Bot, etc.)")

    model_config = ConfigDict(from_attributes=True)


class GitHubCommitData(BaseModel):
    """Inner commit data from the commits list endpoint."""

    message: str = Field(..., description="Commit message")
    author: GitHubCommitAuthor = Field(..., description="Author information")
    committer: GitHubCommitAuthor = Field(..., description="Committer information")
    tree: GitHubCommitTree = Field(..., description="Tree this commit points to")
    url: str | None = Field(default=None, description="API URL for this commit data")
    comment_count: int | None = Field(default=None, description="Number of comments")

    model_config = ConfigDict(from_attributes=True)


class GitHubCommitListItem(BaseModel):
    """A commit item from the commits list endpoint (GET /repos/{owner}/{repo}/commits)."""

    sha: str = Field(..., description="SHA of the commit")
    url: str = Field(..., description="API URL for this commit")
    html_url: str | None = Field(default=None, description="HTML URL for the commit")
    commit: GitHubCommitData = Field(..., description="Inner commit data")
    author: GitHubUser | None = Field(default=None, description="GitHub user who authored")
    committer: GitHubUser | None = Field(default=None, description="GitHub user who committed")
    parents: list[GitHubCommitParent] = Field(default_factory=list, description="Parent commits")

    model_config = ConfigDict(from_attributes=True)


# =============================================================================
# Exceptions
# =============================================================================


class GitHubAPIError(Exception):
    """Exception raised when GitHub API returns an error."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        response_body: dict | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.response_body = response_body or {}

    def __str__(self) -> str:
        if self.status_code:
            return f"GitHubAPIError({self.status_code}): {self.message}"
        return f"GitHubAPIError: {self.message}"


class GitHubRateLimitError(GitHubAPIError):
    """Exception raised when GitHub API rate limit is exceeded."""

    pass


class GitHubNotFoundError(GitHubAPIError):
    """Exception raised when a GitHub resource is not found."""

    pass


class GitHubAuthError(GitHubAPIError):
    """Exception raised when GitHub authentication fails."""

    pass


# =============================================================================
# GitHub API Client
# =============================================================================


class GitHubAPIClient:
    """Async client for the GitHub REST API."""

    API_VERSION = "2022-11-28"
    DEFAULT_TIMEOUT = 30.0

    def __init__(self, token: str | None = None, timeout: float | None = None, *, token_provider: Callable[[], Awaitable[str]] | None = None, installation_auth: bool = False):
        """
        Initialize GitHub API client.

        Args:
            token: GitHub personal access token or installation token
            timeout: Request timeout in seconds (default: 30)
        """
        self.token = token
        self.token_provider = token_provider
        self.installation_auth = installation_auth
        self.timeout = timeout or self.DEFAULT_TIMEOUT
        self._headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": self.API_VERSION,
        }
        if token:
            self._headers["Authorization"] = f"Bearer {token}"

    async def _request(
        self,
        method: str,
        endpoint: str,
        json_data: dict | None = None,
        *,
        params: dict[str, str | int] | None = None,
    ) -> dict:
        """
        Make an authenticated request to the GitHub API.

        Args:
            method: HTTP method (GET, POST, PATCH, etc.)
            endpoint: API endpoint (e.g., '/repos/owner/repo/git/trees/sha')
            json_data: Optional JSON body for POST/PATCH requests

        Returns:
            Parsed JSON response

        Raises:
            GitHubAPIError: On API errors
            GitHubRateLimitError: When rate limit is exceeded
            GitHubNotFoundError: When resource is not found
            GitHubAuthError: When authentication fails
        """
        headers = self._headers.copy()
        if self.token_provider:
            headers["Authorization"] = f"Bearer {await self.token_provider()}"

        async with http_client(self.timeout) as client:
            try:
                response = await github_request(client,
                    method=method,
                    path=endpoint,
                    params=params,
                    headers=headers,
                    json=json_data,
                )

                # Handle specific error codes
                if response.status_code == 401:
                    raise GitHubAuthError(
                        "GitHub authentication failed. Check your token.",
                        status_code=401,
                    )

                if rate_limited(response):
                    reset_time = response.headers.get("X-RateLimit-Reset", "unknown")
                    raise GitHubRateLimitError(
                        f"GitHub rate limit exceeded. Resets at: {reset_time}",
                        status_code=response.status_code,
                    )
                if response.status_code == 403:
                    raise GitHubAuthError(
                        "Access forbidden. Check token permissions.",
                        status_code=403,
                    )

                if response.status_code == 404:
                    raise GitHubNotFoundError(
                        f"Resource not found: {endpoint}",
                        status_code=404,
                    )

                # Raise for other HTTP errors
                response.raise_for_status()

                return response.json()

            except httpx.HTTPStatusError as e:
                # Try to parse error response
                error_body = {}
                try:
                    error_body = e.response.json()
                except ValueError as parse_err:
                    # Non-JSON error body — fall back to str(e) as message
                    logger.debug(f"GitHub error response was not JSON: {parse_err}")

                error_message = error_body.get("message", str(e))
                raise GitHubAPIError(
                    error_message,
                    status_code=e.response.status_code,
                    response_body=error_body,
                ) from e

            except httpx.TimeoutException as e:
                raise GitHubAPIError(
                    f"Request timed out after {self.timeout}s: {endpoint}"
                ) from e

            except httpx.RequestError as e:
                raise GitHubAPIError(f"Request failed: {e}") from e

    # =========================================================================
    # Commit History
    # =========================================================================

    async def list_commits(
        self,
        repo: str,
        sha: str | None = None,
        per_page: int = 30,
        page: int = 1,
    ) -> list[GitHubCommitListItem]:
        """
        List commits for a repository branch.

        Uses the REST API endpoint GET /repos/{owner}/{repo}/commits which returns
        richer commit data than the Git Data API, including GitHub user info.

        Args:
            repo: Repository in 'owner/repo' format
            sha: Branch name or commit SHA to list commits from (default: default branch)
            per_page: Number of commits per page (default: 30, max: 100)
            page: Page number for pagination (default: 1)

        Returns:
            List of commit items with full metadata

        Raises:
            GitHubAPIError: On API errors
        """
        endpoint = f"/repos/{_validate_repo(repo)}/commits"
        params: dict[str, str | int] = {}

        if sha:
            # `sha` here can be a branch name or a commit SHA; the ref
            # validator covers both shapes safely.
            params["sha"] = _validate_ref(sha)
        if per_page != 30:
            params["per_page"] = int(per_page)
        if page != 1:
            params["page"] = int(page)

        logger.debug(f"Listing commits: {repo} (sha={sha}, per_page={per_page}, page={page})")

        data = await self._request("GET", endpoint, params=params)

        # The response is a list of commit objects
        return [GitHubCommitListItem.model_validate(item) for item in data]

    # =========================================================================
    # Repository & Branch Operations (for config/setup)
    # =========================================================================

    async def list_repositories(self, max_repos: int = 500) -> list[dict]:
        """
        List accessible GitHub repositories for the authenticated user.

        Args:
            max_repos: Maximum number of repositories to return (default: 500)

        Returns:
            List of repository dicts with name, full_name, description, url, private

        Raises:
            GitHubAPIError: On API errors
        """
        logger.debug(f"Listing repositories (max: {max_repos})")

        repos: list[dict] = []
        page = 1
        per_page = 100  # GitHub max

        while len(repos) < max_repos:
            endpoint = "/installation/repositories" if self.installation_auth else "/user/repos"
            params: dict[str, str | int] = {"per_page": per_page, "page": page}
            if not self.installation_auth:
                params["sort"] = "updated"
            data = await self._request("GET", endpoint, params=params)
            if self.installation_auth:
                data = data["repositories"]

            if not data:
                break

            for repo in data:
                repos.append(
                    {
                        "name": repo["name"],
                        "full_name": repo["full_name"],
                        "description": repo.get("description"),
                        "url": repo["html_url"],
                        "private": repo["private"],
                    }
                )

                if len(repos) >= max_repos:
                    logger.warning(
                        f"Reached repository limit of {max_repos}. "
                        "Some repositories may not be shown."
                    )
                    break

            # Check if we got a full page (more might be available)
            if len(data) < per_page:
                break

            page += 1

        logger.debug(f"Found {len(repos)} repositories")
        return repos

    async def list_branches(self, repo: str) -> list[dict]:
        """
        List branches in a repository.

        Args:
            repo: Repository in 'owner/repo' format

        Returns:
            List of branch dicts with name, protected, commit_sha

        Raises:
            GitHubAPIError: On API errors
        """
        logger.debug(f"Listing branches for {log_safe(repo)}")

        endpoint = f"/repos/{_validate_repo(repo)}/branches"
        data = await self._request("GET", endpoint, params={"per_page": 100})

        branches = []
        for branch in data:
            branches.append(
                {
                    "name": branch["name"],
                    "protected": branch.get("protected", False),
                    "commit_sha": branch["commit"]["sha"],
                }
            )

        logger.debug(f"Found {len(branches)} branches in {log_safe(repo)}")
        return branches

    async def repository_metadata(self, repo: str) -> dict:
        return await self._request("GET", f"/repos/{_validate_repo(repo)}")

    async def get_checkout_sha(self, repo: str, tracking: str, ref: str | None) -> str:
        """Resolve a branch or release to its commit, including annotated tags."""
        if tracking == "branch" and not ref:
            ref = (await self.repository_metadata(repo)).get("default_branch")
        if tracking not in {"branch", "latest_release"} or not ref or ".." in ref or ref.startswith(("-", "/")):
            raise GitHubAPIError("Invalid Solution deployment reference.")
        kind = "heads" if tracking == "branch" else "tags"
        commit = await self._request("GET", f"/repos/{_validate_repo(repo)}/commits/{kind}/{ref}")
        sha = commit.get("sha")
        if not isinstance(sha, str) or not re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", sha):
            raise GitHubAPIError("GitHub did not return a valid deployment commit.")
        return sha

    async def latest_stable_release(self, repo: str) -> str | None:
        """GitHub's Latest designation is repository-wide and can override publication order."""
        try:
            release = await self._request("GET", f"/repos/{_validate_repo(repo)}/releases/latest")
        except GitHubNotFoundError:
            return None
        if release.get("draft") is not False or release.get("prerelease") is not False:
            return None
        tag = release.get("tag_name")
        if not isinstance(tag, str) or not tag.strip() or tag.startswith("-"):
            return None
        return tag

    async def list_tags(self, repo: str) -> list[dict]:
        """List the first page of repository tags without exposing provider data."""
        endpoint = f"/repos/{_validate_repo(repo)}/tags"
        data = await self._request("GET", endpoint, params={"per_page": 100})
        if not isinstance(data, list):
            raise GitHubAPIError("GitHub returned an invalid tags response.")
        return [{"name": item["name"]} for item in data if isinstance(item.get("name"), str)]

    async def list_releases(self, repo: str) -> list[dict]:
        """List published and draft releases, including their checkout tag."""
        endpoint = f"/repos/{_validate_repo(repo)}/releases"
        data = await self._request("GET", endpoint, params={"per_page": 100})
        if not isinstance(data, list):
            raise GitHubAPIError("GitHub returned an invalid releases response.")
        releases = []
        for item in data:
            tag = item.get("tag_name")
            if not isinstance(tag, str):
                continue
            name = item.get("name")
            releases.append({
                "name": name if isinstance(name, str) and name else tag,
                "tag_name": tag, "prerelease": bool(item.get("prerelease")),
                "draft": bool(item.get("draft")),
            })
        return releases

    async def create_repository(
        self,
        name: str,
        description: str | None = None,
        private: bool = True,
        organization: str | None = None,
    ) -> dict:
        """
        Create a new GitHub repository.

        Args:
            name: Repository name
            description: Repository description
            private: Whether repository should be private (default: True)
            organization: Optional organization to create repo under

        Returns:
            Dict with full_name, url, clone_url

        Raises:
            GitHubAPIError: On API errors
        """
        logger.debug(f"Creating repository: {log_safe(name)} (org: {log_safe(organization)})")

        request_data = {
            "name": name,
            "description": description or "",
            "private": private,
        }

        if organization:
            endpoint = f"/orgs/{_validate_org(organization)}/repos"
        else:
            endpoint = "/user/repos"

        data = await self._request("POST", endpoint, json_data=request_data)

        result = {
            "full_name": data["full_name"],
            "url": data["html_url"],
            "clone_url": data["clone_url"],
        }

        logger.info(f"Created repository: {result['full_name']}")
        return result
