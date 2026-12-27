"""CLI compatibility contract tripwire.

Two jobs:

1. **Legacy bridge sync** — the CLI and server copies of the frozen version-10
   transition marker must agree while ``GET /api/version`` exposes it for CLIs
   released before minimum-version gating was restored.

2. **Tripwire** — a fingerprint over the contract surface the CLI actually
   depends on (the request/response DTOs it sends + the routes it calls). Any
   change to that surface flips the fingerprint, failing this test until the
   author makes an explicit decision: raise ``MIN_CLI_VERSION`` to the release
   containing a CLI-impacting/breaking change, or just refresh the fingerprint
   for a compatible additive/cosmetic change. This makes a missed compatibility
   decision a red test instead of a production incident.

The fingerprint is computed live, in-process, and only ever compared to a
constant committed in THIS file — never shipped or compared across machines —
so cross-machine schema-serialization differences are irrelevant.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import sys

# Standalone bifrost SDK package import (mirrors test_contracts_parity.py).
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from bifrost.contract_version import CONTRACT_VERSION as CLI_CONTRACT_VERSION  # noqa: E402
from shared.contract_version import CONTRACT_VERSION as SERVER_CONTRACT_VERSION  # noqa: E402
from shared import models as _shared_contracts  # noqa: E402

# DTOs the CLI sends/receives. Server-canonical classes (the wire truth).
from src.models.contracts.agent_runs import (  # noqa: E402
    AgentRunCreateRequest,
    AgentRunEnqueueRequest,
    AgentRunEnqueueResponse,
)
from src.models.contracts.agents import AgentCreate, AgentUpdate  # noqa: E402
from src.models.contracts.applications import (  # noqa: E402
    ApplicationCreate,
    ApplicationUpdate,
)
from src.models.contracts.platform_jobs import (  # noqa: E402
    PlatformJobAccepted,
    PlatformJobPublic,
)
from src.models.contracts.access_checks import (  # noqa: E402
    AccessExplanation,
    AccessTrace,
)
from src.models.contracts.audit import AuditLogListResponse  # noqa: E402
from src.models.contracts.audit_retention import AuditRetentionStatus  # noqa: E402
from src.models.contracts.identities import IdentityCreate, IdentityPublic  # noqa: E402
from src.models.contracts.base_role_defaults import BaseRoleDefaultsResponse, BaseRoleDefaultsUpdate  # noqa: E402
from src.models.contracts.permissions import PermissionCatalogEntry  # noqa: E402
from src.models.contracts.role_assignments import (  # noqa: E402
    UserRoleAssignmentsResponse,
)
from src.models.contracts.run_retention import RunRetentionStatus  # noqa: E402
from src.models.contracts.user_access import UserAccessMap  # noqa: E402
from src.models.contracts.claims import CustomClaimCreate, CustomClaimUpdate  # noqa: E402
from src.models.contracts.config import ConfigCreate, ConfigUpdate  # noqa: E402
from src.models.contracts.events import (  # noqa: E402
    EventSourceCreate,
    EventSourceUpdate,
    EventSubscriptionCreate,
    EventSubscriptionUpdate,
)
from src.models.contracts.executions import (  # noqa: E402
    WorkflowExecutionRequest,
    WorkflowExecutionResponse,
)
from src.models.contracts.forms import FormCreate, FormUpdate  # noqa: E402
from src.models.contracts.integrations import (  # noqa: E402
    IntegrationCreate,
    IntegrationInstanceCreate,
    IntegrationInstanceUpdate,
    IntegrationMappingCreate,
    IntegrationMappingUpdate,
    IntegrationUpdate,
)
from src.models.contracts.organizations import (  # noqa: E402
    OrganizationCreate,
    OrganizationUpdate,
)
from src.models.contracts.solutions import (  # noqa: E402
    SolutionDeployEnqueued,
    SolutionDeployJobStatus,
)
from src.models.contracts.policy_rule import PolicyRuleCreate, PolicyRuleUpdate  # noqa: E402
from src.models.contracts.services import ServicePolicyUpdate  # noqa: E402
from src.models.contracts.tables import TableCreate, TableUpdate  # noqa: E402
from src.models.contracts.recommended_access import RecommendedAccess  # noqa: E402
from src.models.contracts.users import RoleCreate, RoleUpdate  # noqa: E402
from src.models.contracts.workflows import WorkflowUpdateRequest  # noqa: E402

import inspect  # noqa: E402

from pydantic import BaseModel  # noqa: E402

from src.models.contracts.agents import ThreadShareRequest, ThreadUpdateRequest, ThreadPublic
from bifrost.models import (  # noqa: E402
    AgentAddressedResult, ThreadAppendRequest, ThreadAppendResponse,
)

from src.models.contracts import cli as _cli_contracts  # noqa: E402

# ---------------------------------------------------------------------------
# The contract surface the CLI depends on.
# ---------------------------------------------------------------------------

#: The explicit CRUD + execute DTOs the `bifrost <entity>` command surface uses.
_COMMAND_DTOS: list[type] = [
    BaseRoleDefaultsResponse,
    BaseRoleDefaultsUpdate,
    OrganizationCreate,
    OrganizationUpdate,
    RoleCreate,
    RoleUpdate,
    WorkflowUpdateRequest,
    WorkflowExecutionRequest,
    WorkflowExecutionResponse,
    FormCreate,
    FormUpdate,
    AgentCreate,
    AgentUpdate,
    AgentRunCreateRequest,
    AgentRunEnqueueRequest,
    AgentRunEnqueueResponse,
    ThreadAppendRequest,
    ThreadAppendResponse,
    ThreadShareRequest, ThreadUpdateRequest, ThreadPublic,
    AgentAddressedResult,
    ApplicationCreate,
    ApplicationUpdate,
    PlatformJobAccepted,
    PlatformJobPublic,
    IntegrationCreate,
    IntegrationUpdate,
    IntegrationInstanceCreate,
    IntegrationInstanceUpdate,
    IntegrationMappingCreate,
    IntegrationMappingUpdate,
    ConfigCreate,
    ConfigUpdate,
    CustomClaimCreate,
    CustomClaimUpdate,
    TableCreate,
    TableUpdate,
    EventSourceCreate,
    EventSourceUpdate,
    EventSubscriptionCreate,
    EventSubscriptionUpdate,
    SolutionDeployEnqueued,
    SolutionDeployJobStatus,
    PolicyRuleCreate,
    PolicyRuleUpdate,
    ServicePolicyUpdate,
    UserAccessMap,
    PermissionCatalogEntry,
    UserRoleAssignmentsResponse,
    AccessExplanation,
    AccessTrace,
    AuditLogListResponse,
    RunRetentionStatus,
    AuditRetentionStatus,
    IdentityCreate,
    IdentityPublic,
    RecommendedAccess,
]

#: Every request/response DTO the in-workflow SDK sends/parses against
#: ``/api/sdk/*`` lives in ``src.models.contracts.cli``. We pull them in
#: programmatically, including shared runtime transport models, so a NEW SDK DTO
#: is automatically fingerprinted — no manual
#: list to forget to update. A retype on any of these silently breaks running
#: workflows on a stale CLI, so they belong in the contract.
_SDK_DTOS: list[type] = [
    obj
    for module in (_cli_contracts, _shared_contracts)
    for _name, obj in inspect.getmembers(module, inspect.isclass)
    if issubclass(obj, BaseModel)
    and obj is not BaseModel
    and obj.__module__ == module.__name__
]

#: Request/response DTOs the CLI/SDK sends or parses. Type-aware via JSON Schema.
#: This is the real wire contract: the command DTOs (`bifrost <entity>` /
#: `workflows execute`) plus EVERY SDK DTO (pulled in programmatically, so new
#: ones are auto-covered). A field removed/renamed/retyped here is exactly what
#: silently corrupts a stale CLI, and it is caught completely and automatically.
CONTRACT_FINGERPRINT_MODELS: list[type] = _COMMAND_DTOS + _SDK_DTOS

#: We deliberately do NOT fingerprint the full route list. Route strings are a
#: weak, noisy proxy: hand-listing ~100 `/api/*` paths is perpetually incomplete
#: (every omission is a false-negative), and a route rename produces a clean 404
#: — not the silent corruption a response-shape change causes, which the DTOs
#: above already catch. We keep only `/api/version` itself, since the gate's own
#: handshake depends on that literal path.
CLI_ROUTES: tuple[str, ...] = ("/api/version",)

#: Committed fingerprint of the contract surface above. If a code change flips
#: the live fingerprint, this test fails — update this value, and raise the
#: server's MIN_CLI_VERSION IF the change requires a new CLI. See module docstring.
# Additive Solution build-lookup DTOs; existing CLI/SDK contracts are unchanged.
# Additive Global scope marker on the existing string org_id field; its
# description now documents that value. Existing CLI shapes and minimum version
# are unchanged.
# Additive agent package branding settings models; existing CLI shapes are unchanged.
# Optional form layout and empty authoring slots are additive; --form-schema
# remains an opaque JSON/YAML dictionary, so no newer CLI is required.
# Standalone field placements are additive within that optional layout.
# Integration choice labels are additive metadata; existing scalar options and CLI minimum are unchanged.
# Optional integration workflow shortcuts are additive; existing CLI callers remain compatible.
# Instance selectors/auth metadata are additive; named operations use new routes,
# while omitted selectors preserve Default behavior. CLI minimum is unchanged.
# GitHub setup registration status is additive. Older clients ignore it.
# Optional GitHub installation continuation state is additive. Older clients ignore it.
EXPECTED_CONTRACT_FINGERPRINT = (
    # ApplicationCreate.app_model default flipped inline_v1 → standalone_v2
    # (2026-06-13). CONTRACT_VERSION bumped to 3: an old CLI would default a new
    # `apps create` to v1 against a v2-default server, so old clients are gated.
    #
    # SDKIntegrationsGetRequest gained optional `solution` (2026-06-14,
    # RequiredConnectionUnset escalation). ADDITIVE — an old CLI simply omits the
    # field and keeps silent-None behavior, so no CONTRACT_VERSION bump; fingerprint
    # refreshed only.
    #
    # Solution deploy now returns 202 + deploy_job_id and the CLI polls
    # SolutionDeployJobStatus for the prior summary shape (2026-06-17).
    # CONTRACT_VERSION bumped to 5.
    #
    # Solution deploy now uploads a workspace zip as multipart/form-data instead
    # of the legacy JSON bundle request body (2026-06-21).
    # CONTRACT_VERSION bumped to 6.
    #
    # TablePolicies policies union widened to list[Policy | PolicyRuleRef] (2026-06-23).
    # ADDITIVE: old CLIs send plain inline rules; PolicyRuleRef is a new optional
    # variant — no old client is broken. Fingerprint refreshed only.
    #
    # PolicyRuleCreate + PolicyRuleUpdate added to CLI contract surface (2026-06-23).
    # ADDITIVE: new entity group (policy-rule), no existing DTOs changed.
    # Fingerprint refreshed only.
    #
    # Solution install (zip + from-repo) is now async: POST /install and
    # /install/from-repo return 202 + deploy_job_id (was 200/201 + Solution) and
    # the CLI/UI poll SolutionDeployJobStatus for the solution_id. That job status'
    # install_id widened to nullable (a zip install resolves its target inside the
    # job) — a response-shape change the CLI parses (2026-07-02).
    # CONTRACT_VERSION bumped to 7.
    #
    # Application publish now returns 202 + a standardized platform job instead
    # of ApplicationPublic, and the CLI polls PlatformJobPublic for durable
    # progress/result/error (2026-07-28). CONTRACT_VERSION bumped to 8.
    #
    # Forms gained optional confirmation_markdown (2026-08-04). ADDITIVE: old
    # clients omit it and continue receiving the prior default confirmation.
    #
    # RoleCreate/RoleUpdate gained additive scopes fields (2026-07-30).
    # Old CLIs omit them and retain empty-scope custom-role behavior.
    # Forms also gained optional confirmation_markdown (2026-08-04). All are
    # additive; fingerprint refreshed after merging the contract surfaces.
    #
    # CLI/SDK file write and delete requests gained optional guarded-mutation
    # fields (2026-08-08). ADDITIVE: old clients omit them and retain the prior
    # unconditional behavior; new clients can reject stale writes and deletes.
    #
    # PlatformJobStatus gained `waiting` for durable parent jobs (2026-08-07).
    # CONTRACT_VERSION bumped to 9 because an older CLI cannot parse the new
    # enum value while polling PlatformJobPublic.
    #
    # The server-controlled minimum CLI gate was restored (2026-08-14).
    # CONTRACT_VERSION bumped to 10 as a one-time bridge because CLIs released
    # while min_cli_version was absent cannot honor that floor themselves.
    #
    # LLM configuration provider enums gained `google` (2026-08-14). ADDITIVE:
    # old clients can keep selecting OpenAI-compatible or Anthropic providers.
    #
    # SDK AI completion requests gained optional file inputs (2026-08-15).
    # ADDITIVE: old SDK clients omit the field and keep text-only behavior.
    #
    # PlatformJobPublic gained optional memory_required_bytes (2026-08-23).
    # ADDITIVE: old clients ignore the scheduler admission detail.
    #
    # Agent create/update replaced the raw llm_model field with llm_profile_id
    # (2026-08-22). BREAKING: older CLIs cannot express reusable model profiles,
    # and SDK AI model info no longer reports the removed profile max_tokens
    # value. Both ship behind the same unreleased 1.2.3 minimum CLI boundary.
    #
    # SDK AI completion requests gained optional `profile` (2026-08-23).
    # ADDITIVE: older SDKs omit it and continue using the Primary assignment.
    #
    # EventSubscriptionCreate's filter_expression description now documents
    # its enforced JMESPath-compatible behavior (2026-08-26). COSMETIC: the
    # field shape is unchanged; fingerprint refreshed only.
    #
    # WorkflowParameter gained optional python_type and json_schema fields
    # (2026-09-04). ADDITIVE: older clients ignore the richer tool-contract
    # metadata, so the fingerprint is refreshed without raising MIN_CLI_VERSION.
    #
    # IntegrationCreate/IntegrationUpdate gained optional description
    # (2026-09-09). ADDITIVE: older clients omit it and keep existing behavior.
    #
    # Solution access flags renamed with dual-name compat (2026-09-16, SPIKE).
    # allow_outbound_access is canonical; global_repo_access is still accepted
    # on input and emitted (deprecated) on output. allow_inbound_access added
    # (default true). WorkflowExecutionRequest/EmitEventRequest gained optional
    # caller_solution(_id). ADDITIVE: old clients use the old key / omit the
    # new fields and keep prior behavior; fingerprint refreshed only.
    #
    # PlatformJobPublic gained execution_backend (2026-09-17). ADDITIVE: old
    # clients ignore the placement detail and keep polling status as before.
    #
    # PlatformJobStatus gained requires_action (2026-09-21). BREAKING: older
    # polling CLIs cannot parse the new PlatformJobPublic enum value, so
    # MIN_CLI_VERSION was raised to 1.4.2. CONTRACT_VERSION remains frozen.
    #
    # ServicePolicyUpdate newly fingerprinted (2026-09-22): `bifrost services
    # update` sends it (greenfield coverage — no old CLI sends this DTO, so
    # nothing breaks). Fingerprint refreshed only.
    #
    # Local-runner removal (2026-09-27): the 10 CLISession*/CLIRegisteredWorkflow
    # DTOs (only ever sent by the now-deleted `bifrost run --interactive`
    # session flow, which has been unreachable since the CLI-session web UI
    # was deleted in bd4483e9a on 2026-06-05) are removed from
    # src.models.contracts.cli, dropping out of _SDK_DTOS. An old CLI running
    # --interactive now 404s loudly registering the session instead of
    # reaching an already-dead browser page — a clean failure. Separately,
    # executions drop ``session_id``; SDKs <= 1.4.1 declare it as a required
    # (nullable, no default) field on WorkflowExecution and would fail to parse
    # execution reads. The existing MIN_CLI_VERSION = 1.4.2 floor (unreleased
    # at the time of this change) already hard-blocks those CLIs, so no
    # further bump — this must ship in 1.4.2 or MIN_CLI_VERSION must move to
    # the first release that contains it.
    #
    # TableUpdate gained optional organization_id (2026-09-27, RBAC R1b batch
    # 4): rescoping a table is now supported via PATCH. ADDITIVE: old CLIs
    # simply never send it and retain the prior no-rescope behavior.
    # Fingerprint refreshed only.
    #
    # RoleCreate/RoleUpdate/RolePublic lost `permissions` (2026-09-29, RBAC
    # R2b: base roles + role_permissions table replace the free-form JSONB
    # column). CLI-IMPACTING: an old CLI's `bifrost roles create/update
    # --permissions ...` would send a field the server no longer accepts,
    # and `RolePublic.permissions` disappears from responses an old CLI
    # parses. 1.4.2 is unreleased (latest tag v1.4.1) and ships this
    # change, so it is already the first compatible release — MIN_CLI_VERSION
    # stays 1.4.2 (api/shared/version.py); fingerprint refreshed only.
    #
    # WebhookSourceConfig.config description (2026-10-01): documents that a
    # "secret" key is write-only (stored encrypted, never returned; omit to
    # keep, null/"" to clear). COSMETIC: the schema shape is unchanged and old
    # CLIs send the same body. Fingerprint refreshed only.
    #
    # Access and retention response shapes newly fingerprinted (2026-10-06):
    # `bifrost users access/roles`, `permissions catalog`, `audit list/explain`
    # and `retention` parse UserAccessMap, PermissionCatalogEntry,
    # UserRoleAssignmentsResponse, AccessExplanation/AccessTrace,
    # AuditLogListResponse, RunRetentionStatus and AuditRetentionStatus. The
    # commands ship with these DTOs, so no released CLI parses an older shape
    # (greenfield coverage). Fingerprint refreshed only.
    #
    # PermissionCatalogEntry gained `names` and Title Case `area` values
    # (2026-10-06, Graph-style permission display names). Same unreleased
    # commands as above, so no released CLI parses the older shape.
    # Fingerprint refreshed only.
    #
    # Identity shapes newly fingerprinted (2026-10-06): `bifrost users create
    # --identity` sends IdentityCreate and parses IdentityPublic, and
    # `bifrost workflows requirements/grant` parse WorkflowRequirements. The
    # commands ship with these DTOs (greenfield coverage). Fingerprint
    # refreshed only.
    #
    # WorkflowRequirement gained `organization_id` (2026-10-06): the
    # organization a reach item targets or a policy role's grant is placed at.
    # ADDITIVE: the same unreleased commands, and the CLI reads items by key.
    # Fingerprint refreshed only.
    #
    # Requirements became Recommended Access (2026-10-06): WorkflowRequirements
    # is now RecommendedAccess (items RecommendedAccessItem, grant
    # RecommendedGrant), served at /recommended-access and parsed by `bifrost
    # workflows recommendations/grant`. Same shape, renamed; the route and the
    # commands are unreleased. Fingerprint refreshed only.
    #
    # AccessExplanation.then became nullable and NowUnavailable gained
    # `inputs_not_stored` (2026-10-07): older and worker-written access checks
    # stored no trace, or no inputs either. `bifrost audit explain` is
    # unreleased and ships handling both. Fingerprint refreshed only.
    #
    # AuditLogEntry gained `workflow_name`, AuditLogActor `home_organization_id`
    # and `home_organization_name`, and RoleUserSummary `identity_kind`
    # (2026-10-07): optional additive fields the CLI ignores. Fingerprint
    # refreshed only.
    #
    # NowUnavailable gained `run_as_user_missing` (2026-10-09): a stored
    # `run_as` check whose user no longer exists. `bifrost audit explain` is
    # still unreleased and ships handling it. Fingerprint refreshed only.
    #
    # WorkflowExecutionRequest.run_as description now names Impersonate Users
    # (2026-10-09). COSMETIC: description text only. Fingerprint refreshed only.
    #
    # Agent run launch shapes newly fingerprinted, with optional `run_as`
    # (2026-10-10): the SDK sends AgentRunEnqueueRequest and parses
    # AgentRunEnqueueResponse (which echoes `run_as_user_id`), and
    # AgentRunCreateRequest is the /execute body. ADDITIVE: old clients omit
    # `run_as` and ignore the echo. Fingerprint refreshed only.
    # Solution local development context request/response (2026-10-16).
    # ADDITIVE: new capability endpoint; existing DTOs are unchanged.
    # Combined with the compatible audit-surface description in PR #992.
    # Shared runtime logging, service control and provider-cache DTOs are now
    # fingerprinted alongside Solution preview and SDK command contracts.
    # These transports are additive and ship with the existing 1.4.2 floor;
    # the legacy contract marker remains frozen. The execution scope description
    # now documents original reach and the named execution permission.
    # SDKIntegrationsListMappingsRequest.scope is documented as accepted and
    # ignored (description only; the field is unchanged).
    # AuditLogEntry and AuditLogActor gained optional browser-impersonation
    # provenance (2026-10-19). ADDITIVE: existing CLI audit readers ignore
    # unknown fields, so the compatible 1.4.2 floor remains unchanged.
    # The existing users.impersonate catalog description also names browser sessions.
    #
    # File move request/response DTOs for `bifrost files move` (2026-10-20).
    # ADDITIVE: new CLI command and routes; existing DTOs are unchanged.
    # DeviceAuthorizeRequest is now shared (2026-10-27). Its wire shape is
    # unchanged; approval and denial use distinct routes. Fingerprint only.
    # App SDK upgrade settings and the historical manual-job model (2026-10-30).
    # ADDITIVE shared models; existing CLI contracts and minimum are unchanged.
    # Hosted App SDK provenance adds optional sdk_binding_api_major. Existing
    # clients can ignore the additive field; the CLI minimum remains unchanged.
    # External capacity models and daily UsageReport are both additive.
    # Preserve both merged surfaces; existing CLI/SDK shapes and minimum stay unchanged.
    # Workflow conversion commands and report DTOs are additive; CLI compatibility is unchanged.
    # App consent models are additive; existing CLI minimum stays unchanged.
    # The existing org_id string also accepts the additive Global scope marker.
    # Only its description changes in the DTO; existing CLI shapes and minimum stay unchanged.
    #
    # SDK exact integration-mapping lookup (2026-11-03, #1016). ADDITIVE: new
    # find_mapping request/response DTOs plus the worker-socket route; existing
    # get/list/get_mapping shapes are unchanged, so the CLI minimum is unchanged.
    # Default-base-role commands and optional explicit identity base roles are additive.
    # Additive GitHub App setup models and optional Git connection fields.
    # Existing CLI requests and MIN_CLI_VERSION remain compatible.
    # Workflow admission priority is an optional update field. Existing CLIs
    # omit it and retain automatic/legacy-normal scheduling.
    # Private Solution source IDs and setup purpose/scope are additive (2026-11-09).
    # Preserve both merged surfaces; existing CLI minimum stays unchanged.
    # Inline-code permission clarification only changes an existing field description.
    # CLI shapes and MIN_CLI_VERSION remain unchanged.
    # Browser frame sign-in adds shared DTOs without changing a CLI/SDK wire shape.
    # #1339 adds read-only worker inventory DTOs; existing CLI contracts are unchanged.
    # Addressed agent intake and the optional worker drain acknowledgement are additive.
    # Magic login and its optional presentation branding are additive.
    # Browser-only magic login settings models are also additive.
    # Thread append replaces receive/record_sent. The 2.1.1 development floor
    # already requires the matching build for this breaking SDK change.
    # Optional archival settings preserve the days-only legacy update.
    # Additive named GitHub connections and Solution reference discovery.
    # Optional Solution release tracking and automatic deployment settings.
    # Personal connections add optional fields and new commands.
    # Organization control for personal routines is optional.
    # Worker inventory adds an optional exact-instance filter. Existing CLI calls are unchanged.
    # The signed embed run-page opt-in adds an optional form setting.
    # Instance drain adds a new operator response without changing existing DTOs.
    # Additive App installation save request and optional connection inventory metadata.
    # Solution Git sources expose an optional GitHub App id for UI grouping;
    # personal-access-token sources return null, and older CLIs ignore it.
    # GitHub App setup requests gained optional connect_installations. Existing
    # CLI setup flows omit it and retain their explicit selection behavior.
    # Optional setup history and replacement credentials preserve existing CLI requests.
    # Provider discovery metadata and explicit webhook repair are additive.
    # Optional agent knowledge destinations and namespace creation default to no writes.
    "644dbcdb8cc7b5242bd275e8b5dcca46bffdf40d4c8f3368589e1dc4ce365d9b"
)


def _fingerprint(models: list[type], routes: tuple[str, ...]) -> str:
    """Deterministic sha256 over model JSON schemas + the route list."""
    h = hashlib.sha256()
    for model in sorted(models, key=lambda m: m.__name__):
        schema = model.model_json_schema()
        h.update(model.__name__.encode())
        h.update(json.dumps(schema, sort_keys=True).encode())
    h.update(json.dumps(sorted(routes)).encode())
    return h.hexdigest()


def test_cli_and_server_contract_version_agree() -> None:
    """The two copies of the frozen transition marker must match."""
    assert CLI_CONTRACT_VERSION == SERVER_CONTRACT_VERSION, (
        f"CONTRACT_VERSION drift: CLI={CLI_CONTRACT_VERSION} "
        f"(api/bifrost/contract_version.py) vs "
        f"server={SERVER_CONTRACT_VERSION} (api/shared/contract_version.py). "
        "The legacy transition marker must remain synchronized."
    )


def test_contract_fingerprint_tripwire() -> None:
    """A change to the CLI-consumed contract surface forces a decision."""
    current = _fingerprint(CONTRACT_FINGERPRINT_MODELS, CLI_ROUTES)
    assert current == EXPECTED_CONTRACT_FINGERPRINT, (
        "A CLI-consumed contract (DTO schema) changed.\n"
        f"  current fingerprint: {current}\n"
        "  - CLI-IMPACTING/BREAKING change (field removed/renamed/retyped, "
        "response shape the CLI parses changed): raise MIN_CLI_VERSION in "
        "api/shared/version.py to the release containing the compatible CLI, "
        "then update EXPECTED_CONTRACT_FINGERPRINT below.\n"
        "  - COSMETIC/ADDITIVE (description tweak, new optional field the CLI "
        "ignores): just update EXPECTED_CONTRACT_FINGERPRINT; leave the frozen "
        "legacy contract marker and MIN_CLI_VERSION unchanged.\n"
        "See test_contract_version.py module docstring."
    )
