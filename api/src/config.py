"""
Application Configuration

Uses pydantic-settings for environment variable loading with validation.
All configuration is centralized here for easy management.
"""

from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_network
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AliasChoices, Field, SecretStr, computed_field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """
    Application settings loaded from environment variables.

    Environment variables can be set directly or via .env file.
    All secrets should be provided via environment variables in production.
    """

    model_config = SettingsConfigDict(
        env_prefix="BIFROST_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    worker_capacity_url: str | None = Field(default=None, description="External physical-capacity provider HTTPS endpoint")
    worker_capacity_token: SecretStr | None = Field(default=None, repr=False, exclude=True)

    # ==========================================================================
    # Environment
    # ==========================================================================
    environment: Literal["development", "testing", "production"] = Field(
        default="development",
        description="Runtime environment"
    )

    debug: bool = Field(
        default=False,
        description="Enable debug mode"
    )

    usage_reporting_enabled: bool = Field(
        default=True,
        description="Send pseudonymous daily aggregate usage reports from production installations",
    )

    product_updates_bundle_path: Path = Field(
        default=Path("/app/product-updates.bundle.json"),
        description="Immutable approved Product Updates bundle mounted into this API image",
    )

    # ==========================================================================
    # Database (PostgreSQL)
    # ==========================================================================
    database_url: str = Field(
        default="postgresql+asyncpg://bifrost:bifrost_dev@localhost:5432/bifrost",
        description="Async PostgreSQL connection URL"
    )

    database_url_sync: str = Field(
        default="postgresql://bifrost:bifrost_dev@localhost:5432/bifrost",
        description="Sync PostgreSQL connection URL (for Alembic)"
    )

    database_application_name: str = Field(
        default="bifrost",
        description=(
            "application_name reported by every connection this process opens. "
            "A database_application_name set in the DSN takes precedence."
        ),
    )

    database_idle_in_transaction_timeout_ms: int | None = Field(
        default=None,
        ge=0,
        le=2147483647,
        description=(
            "idle_in_transaction_session_timeout applied to every "
            "transaction on every connection, in milliseconds. 0 disables "
            "the timeout. Unset preserves the database policy."
        ),
    )

    database_statement_timeout_ms: int | None = Field(
        default=None,
        ge=0,
        le=2147483647,
        description=(
            "statement_timeout applied to every transaction on every "
            "connection, in milliseconds. Unset preserves the database policy; "
            "0 explicitly disables the timeout."
        ),
    )

    database_pool_size: int = Field(
        default=5,
        description=(
            "Base main-pool connection allowance. For bounded settings, the "
            "main pool retains this plus database_max_overflow for reuse; "
            "connections open lazily. Zero preserves SQLAlchemy's unlimited pool."
        )
    )

    database_max_overflow: int = Field(
        default=10,
        description=(
            "Additional main-pool connection allowance, retained for reuse "
            "within the same total connection ceiling. -1 preserves "
            "SQLAlchemy's unlimited overflow."
        )
    )

    database_dispatch_pool_size: int = Field(
        default=4,
        description=(
            "Connections kept for accepting workflow runs. Separate from the "
            "main pool so request handlers holding a connection never wait on "
            "each other for a second one."
        ),
    )

    database_dispatch_max_overflow: int = Field(
        default=6,
        description="Max overflow connections for the work-acceptance pool",
    )

    # ==========================================================================
    # Legacy broker
    # ==========================================================================
    rabbitmq_url: str | None = Field(
        default=None,
        description=(
            "RabbitMQ of an earlier release. While reachable, work it left "
            "queued is moved into PostgreSQL; remove it once drained."
        ),
    )

    # ==========================================================================
    # Workflow Execution
    # ==========================================================================
    # Every execution forks a fresh one-shot worker. Executors admit work by
    # memory (src.services.memory_requests), not by count.
    execution_timeout_seconds: int = Field(
        default=300,
        description="Default execution timeout in seconds (5 minutes)"
    )
    graceful_shutdown_seconds: int = Field(
        default=5,
        description="Seconds to wait after SIGTERM before SIGKILL"
    )
    worker_heartbeat_interval_seconds: int = Field(
        default=10,
        description="Interval in seconds between worker heartbeat publications"
    )
    worker_registration_ttl_seconds: int = Field(
        default=30,
        description="TTL in seconds for worker registration in Redis (refreshed by heartbeat)"
    )
    memory_pressure_threshold: float = Field(
        default=0.85,
        description="Reject new forks when container memory usage exceeds this ratio (0.0-1.0)"
    )

    # ==========================================================================
    # Supervised Services (Slice 3)
    # ==========================================================================
    service_claim_interval_seconds: int = Field(
        default=5,
        description="Worker-pull claim loop tick: expire leases, beat owned attempts, claim eligible services"
    )
    service_heartbeat_interval_seconds: int = Field(
        default=10,
        description="Per-owned-attempt supervisor beat: renew DB lease, mirror stop, mint rotation token"
    )
    service_lease_ttl_seconds: int = Field(
        default=60,
        description="DB lease TTL for claimed service attempts"
    )
    service_token_lifetime_seconds: int = Field(
        default=900,
        description="Lifetime of renewable service-scoped credentials (15 min; parent-rotated via Redis)"
    )


    # ==========================================================================
    # Executors and on-demand Kubernetes workers (#769)
    # ==========================================================================
    # Warm workers, Max workers, Worker memory, Largest worker and Idle time
    # live in Settings -> Kubernetes (src.services.kubernetes_execution).
    pool_max_lifetime_seconds: int = Field(
        default=6 * 3600,
        ge=60,
        description="A reusable worker drains (never kills work) after this lifetime",
    )
    pool_start_timeout_seconds: int = Field(
        default=300,
        ge=10,
        description="Seconds a launched worker may take to become ready",
    )
    pool_worker_memory_request_mib: int = Field(default=512, ge=1)
    pool_worker_cpu_request: str = Field(default="250m")
    pool_worker_cpu_limit: str = Field(default="2")

    # ==========================================================================
    # Kubernetes Job identity (worker Jobs and isolated Jobs)
    # ==========================================================================
    # Scaling and isolation policy lives in Settings -> Kubernetes
    # (src.services.kubernetes_execution). These stay deployment env: what a
    # Job runs as is not something a Settings page may choose. Each reads the
    # BIFROST_KUBERNETES_JOB_* name first, then the BIFROST_KUBERNETES_BUILD_*
    # name it replaced (src.services.deployment_environment warns about the
    # latter; the old names are removed in the release after next).
    kubernetes_job_namespace: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "BIFROST_KUBERNETES_JOB_NAMESPACE", "BIFROST_KUBERNETES_BUILD_NAMESPACE"
        ),
        description="Kubernetes namespace for Jobs; defaults to this pod's",
    )
    kubernetes_job_image: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "BIFROST_KUBERNETES_JOB_IMAGE", "BIFROST_KUBERNETES_BUILD_IMAGE"
        ),
        description="Container image for Jobs; defaults to this pod's",
    )
    kubernetes_job_configmap: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "BIFROST_KUBERNETES_JOB_CONFIGMAP", "BIFROST_KUBERNETES_BUILD_CONFIGMAP"
        ),
        description="ConfigMap mounted by Jobs",
    )
    kubernetes_job_secret: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "BIFROST_KUBERNETES_JOB_SECRET", "BIFROST_KUBERNETES_BUILD_SECRET"
        ),
        description="Secret mounted by Jobs",
    )
    kubernetes_job_service_account: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "BIFROST_KUBERNETES_JOB_SERVICE_ACCOUNT",
            "BIFROST_KUBERNETES_BUILD_SERVICE_ACCOUNT",
        ),
        description="Service account Jobs run as",
    )
    kubernetes_job_cpu_request: str = Field(
        default="250m",
        validation_alias=AliasChoices(
            "BIFROST_KUBERNETES_JOB_CPU_REQUEST", "BIFROST_KUBERNETES_BUILD_CPU_REQUEST"
        ),
        description="CPU request for one isolated Job",
    )
    kubernetes_job_cpu_limit: str = Field(
        default="1",
        validation_alias=AliasChoices(
            "BIFROST_KUBERNETES_JOB_CPU_LIMIT", "BIFROST_KUBERNETES_BUILD_CPU_LIMIT"
        ),
        description="CPU limit for one isolated Job",
    )
    kubernetes_job_pending_timeout_seconds: int = Field(
        default=300,
        ge=1,
        validation_alias=AliasChoices(
            "BIFROST_KUBERNETES_JOB_PENDING_TIMEOUT_SECONDS",
            "BIFROST_KUBERNETES_BUILD_PENDING_TIMEOUT_SECONDS",
        ),
        description="Seconds before an unstarted isolated Job is stale",
    )

    # ==========================================================================
    # Redis
    # ==========================================================================
    redis_url: str = Field(
        default="redis://localhost:6379/0",
        description="Redis connection URL"
    )

    # ==========================================================================
    # Security
    # ==========================================================================
    secret_key: str = Field(
        description="Secret key for JWT signing and encryption (BIFROST_SECRET_KEY env var required)",
        min_length=32
    )

    algorithm: str = Field(
        default="HS256",
        description="JWT signing algorithm"
    )

    access_token_expire_minutes: int = Field(
        default=30,
        description="Access token expiration time in minutes"
    )

    refresh_token_expire_days: int = Field(
        default=7,
        description="Refresh token expiration time in days"
    )

    jwt_issuer: str = Field(
        default="bifrost-api",
        description="JWT issuer claim for token validation"
    )

    jwt_audience: str = Field(
        default="bifrost-client",
        description="JWT audience claim for token validation"
    )


    oauth_require_mfa: bool = Field(
        default=False,
        description="If True, require MFA even for OAuth users"
    )

    # ==========================================================================
    # CORS
    # ==========================================================================
    cors_origins: str = Field(
        default="http://localhost:3000",
        description="Comma-separated list of allowed CORS origins"
    )

    @computed_field
    @property
    def cors_origins_list(self) -> list[str]:
        """Parse CORS origins into a list."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    # ==========================================================================
    # Client addresses
    # ==========================================================================
    trusted_proxy_cidrs: Annotated[tuple[IPv4Network | IPv6Network, ...], NoDecode] = Field(
        default=(),
        description=(
            "Comma-separated CIDRs of public-address proxies (for example a CDN) "
            "whose X-Forwarded-For hops are trusted in addition to private, "
            "loopback, link-local and CGNAT ranges"
        ),
    )

    @field_validator("trusted_proxy_cidrs", mode="before")
    @classmethod
    def parse_trusted_proxy_cidrs(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        networks: list[IPv4Network | IPv6Network] = []
        for entry in value.split(","):
            entry = entry.strip()
            if not entry:
                continue
            try:
                networks.append(ip_network(entry, strict=False))
            except ValueError as exc:
                raise ValueError(f"Invalid trusted proxy CIDR {entry!r}") from exc
        return tuple(networks)

    # ==========================================================================
    # S3 Storage (for horizontal scaling)
    # ==========================================================================
    object_storage_provider: Literal["s3", "azure_blob"] = Field(
        default="s3",
        description="Object storage provider. S3 is the default; azure_blob selects the opt-in native Azure Blob backend",
    )
    azure_blob_account_url: str | None = Field(
        default=None,
        description="Azure Blob account endpoint (existing account; Bifrost provisions nothing)",
    )
    azure_blob_account_name: str | None = Field(
        default=None,
        description="Azure Blob account name (optional for standard Azure hostnames; required for custom hostnames and emulators)",
    )
    azure_blob_container: str | None = Field(
        default=None,
        description="Azure Blob container name (existing container; selected provider namespace)",
    )
    azure_blob_auth: Literal["account_key", "managed_identity"] = Field(
        default="managed_identity",
        description="Azure Blob credential mode: explicit account key or managed identity (no developer credential discovery)",
    )
    azure_blob_account_key: SecretStr | None = Field(default=None, repr=False, exclude=True)
    azure_blob_managed_identity_client_id: str | None = Field(
        default=None,
        description="Optional user-assigned managed identity client ID",
    )

    @field_validator("azure_blob_account_url")
    @classmethod
    def validate_blob_url(cls, value: str | None) -> str | None:
        from urllib.parse import urlparse

        if value is None:
            return value
        parsed = urlparse(value)
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1", "azurite"}
        if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Blob account URL must be an account endpoint without credentials, query or fragment")
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
            raise ValueError("Blob account URL requires HTTPS except for local Azurite")
        return value

    @property
    def azure_blob_configured(self) -> bool:
        if not self.azure_blob_account_url or not self.azure_blob_container:
            return False
        if self.azure_blob_auth == "account_key":
            return bool(self.azure_blob_account_key and self.azure_blob_account_key.get_secret_value())
        return self.azure_blob_account_key is None

    @property
    def storage_bucket(self) -> str | None:
        return self.azure_blob_container if self.object_storage_provider == "azure_blob" else self.s3_bucket

    @property
    def storage_configured(self) -> bool:
        return self.azure_blob_configured if self.object_storage_provider == "azure_blob" else self.s3_configured

    s3_multipart_copy_mode: Literal["server", "stream"] = Field(
        default="server",
        description="Large-copy strategy: server-side part copy, or conditional ranged reads and uploads for providers without conditional UploadPartCopy"
    )

    s3_bucket: str | None = Field(
        default=None,
        description="S3 bucket name for workspace storage (required when S3 is configured)"
    )

    s3_endpoint_url: str | None = Field(
        default=None,
        description="S3 endpoint URL (None for AWS, local S3-compatible endpoint for self-hosted storage)"
    )

    s3_access_key: str | None = Field(
        default=None,
        description="S3 access key"
    )

    s3_secret_key: str | None = Field(
        default=None,
        description="S3 secret key"
    )

    s3_region: str = Field(
        default="us-east-1",
        description="S3 region"
    )

    s3_public_endpoint_url: str | None = Field(
        default=None,
        description="Public S3 endpoint URL for presigned URLs (falls back to s3_endpoint_url)"
    )

    @computed_field
    @property
    def s3_configured(self) -> bool:
        """Check if S3 storage is configured."""
        return bool(self.s3_bucket and self.s3_access_key and self.s3_secret_key)

    # ==========================================================================
    # File Storage
    # ==========================================================================
    temp_location: str = Field(
        default="/tmp/bifrost",
        description="Path to temporary storage directory"
    )

    # ==========================================================================
    # Solution Backup Exports
    # ==========================================================================
    solution_export_retention_days: int = Field(
        default=7,
        ge=1,
        description="Days to retain completed solution backup export artifacts",
    )
    solution_export_cleanup_batch_size: int = Field(
        default=100,
        ge=1,
        description="Maximum solution backup export jobs to clean up per scheduler batch",
    )
    solution_export_stale_running_minutes: int = Field(
        default=120,
        ge=1,
        description="Minutes before a running solution backup export job is considered stale",
    )

    # ==========================================================================
    # Default User (for automated deployments and development)
    # ==========================================================================
    default_user_email: str | None = Field(
        default=None,
        description="Default admin user email (creates user on startup if set)"
    )

    default_user_password: str | None = Field(
        default=None,
        description="Default admin user password"
    )

    # ==========================================================================
    # Magic Login Links
    # ==========================================================================
    magic_login_default_seconds: int = Field(default=900, ge=300, le=86400)

    # ==========================================================================
    # MFA Settings
    # ==========================================================================
    mfa_enabled: bool = Field(
        default=True,
        description="Whether MFA is required for password authentication"
    )

    mfa_totp_issuer: str = Field(
        default="Bifrost",
        description="Issuer name for TOTP QR codes"
    )

    mfa_recovery_code_count: int = Field(
        default=10,
        description="Number of recovery codes to generate for MFA"
    )

    mfa_trusted_device_days: int = Field(
        default=30,
        description="Number of days a device stays trusted after MFA verification"
    )

    mfa_setup_token_expire_minutes: int = Field(
        default=15,
        description="MFA setup token expiration time in minutes (longer than verify for setup flow)"
    )

    mfa_verify_token_expire_minutes: int = Field(
        default=5,
        description="MFA verify token expiration time in minutes (during login)"
    )

    mfa_pending_validity_minutes: int = Field(
        default=10,
        description="How long a pending TOTP setup remains valid before regeneration"
    )

    mfa_totp_enrollment_window: int = Field(
        default=2,
        description="TOTP valid window for enrollment (+/- N*30 seconds, more lenient)"
    )

    mfa_totp_login_window: int = Field(
        default=1,
        description="TOTP valid window for login (+/- N*30 seconds, more strict)"
    )

    # ==========================================================================
    # WebAuthn/Passkeys
    # ==========================================================================
    webauthn_rp_id: str = Field(
        default="localhost",
        description="WebAuthn Relying Party ID (must match origin domain)"
    )

    webauthn_rp_name: str = Field(
        default="Bifrost",
        description="WebAuthn Relying Party display name"
    )

    webauthn_origin: str = Field(
        default="http://localhost:3000",
        description="WebAuthn expected origin URLs (comma-separated for multiple)"
    )

    @property
    def webauthn_origins(self) -> list[str]:
        """Parse webauthn_origin into a list of origins."""
        return [o.strip() for o in self.webauthn_origin.split(",") if o.strip()]

    # ==========================================================================
    # Public URL (used for MCP OAuth, workflow URLs, external links)
    # ==========================================================================
    public_url: str = Field(
        default="http://localhost:8000",
        description="Public URL for the Bifrost platform (used for MCP OAuth, workflow URLs, etc.)"
    )

    # ==========================================================================
    # Anthropic API (for Claude Agent SDK)
    # ==========================================================================
    anthropic_api_key: str | None = Field(
        default=None,
        validation_alias="ANTHROPIC_API_KEY",
        description="Anthropic API key for Claude Agent SDK (ANTHROPIC_API_KEY or BIFROST_ANTHROPIC_API_KEY)"
    )

    # ==========================================================================
    # Server
    # ==========================================================================
    host: str = Field(
        default="0.0.0.0",
        description="Server host"
    )

    port: int = Field(
        default=8000,
        description="Server port"
    )

    # ==========================================================================
    # Computed Properties
    # ==========================================================================
    @computed_field
    @property
    def is_development(self) -> bool:
        """Check if running in development mode."""
        return self.environment == "development"

    @computed_field
    @property
    def is_testing(self) -> bool:
        """Check if running in testing mode."""
        return self.environment == "testing"

    @computed_field
    @property
    def is_production(self) -> bool:
        """Check if running in production mode."""
        return self.environment == "production"

    def validate_paths(self) -> None:
        """
        Validate that required filesystem paths exist.

        Creates temp directory if it doesn't exist.

        NOTE: We no longer pre-create /tmp/bifrost/workspace. Purpose-specific
        paths are created on-demand by the services that need them:
        - /tmp/bifrost/temp - Created here for temp operations
        """
        # Create temp location if it doesn't exist
        temp = Path(self.temp_location)
        temp.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    """
    Get cached settings instance.

    Uses lru_cache to ensure settings are only loaded once.
    """
    return Settings()
