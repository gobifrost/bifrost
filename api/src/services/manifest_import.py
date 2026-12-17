"""
Manifest Import Service

Standalone module for importing .bifrost/ manifest files into the database.
Extracts entity resolution logic from GitHubSyncService into a reusable
ManifestResolver class and standalone import functions.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping
from uuid import UUID

import yaml
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from src.services.repo_storage import RepoStorage
    from src.services.sync_ops import SyncOp

from bifrost.manifest import (
    Manifest,
    read_manifest_from_dir,
    validate_manifest_paths,
)
from bifrost.decorator_validation import validate_python_decorators
from bifrost.definition_validation import DefinitionIssue, DefinitionValidationError

logger = logging.getLogger(__name__)


def _confined_worktree_entry(work_dir: Path, path: str) -> Path | None:
    """Resolve one declared manifest path without leaving its worktree."""
    candidate = work_dir / path
    try:
        root = work_dir.resolve()
        candidate.resolve(strict=False).relative_to(root)
        if not candidate.exists() and not candidate.is_symlink():
            return None
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise DefinitionValidationError([
            DefinitionIssue(
                path=path,
                location=(),
                code="unsafe_source_path",
                message="Manifest source must resolve inside the workspace candidate.",
            )
        ]) from exc
    return resolved


def _read_confined_worktree_source(work_dir: Path, path: str) -> str | None:
    """Read a manifest Python source only when it resolves inside its worktree."""
    resolved = _confined_worktree_entry(work_dir, path)
    if resolved is None:
        return None
    if not resolved.is_file():
        return None
    try:
        return resolved.read_text()
    except UnicodeDecodeError as exc:
        raise DefinitionValidationError([
            DefinitionIssue(
                path=path,
                location=(),
                code="invalid_python",
                message="Python source must be valid UTF-8.",
            )
        ]) from exc


def _read_confined_worktree_bytes(work_dir: Path, path: str) -> bytes | None:
    """Read a declared legacy companion file without following escaping links."""
    resolved = _confined_worktree_entry(work_dir, path)
    if resolved is None or not resolved.is_file():
        return None
    return resolved.read_bytes()


def _validate_manifest_paths_or_raise(manifest: Manifest) -> None:
    """Reject unsafe entity paths before a manifest reader creates side effects."""
    errors = validate_manifest_paths(manifest)
    if errors:
        raise DefinitionValidationError([
            DefinitionIssue(
                path=".bifrost/",
                location=(),
                code="unsafe_manifest_path",
                message=error,
            )
            for error in errors
        ])


@dataclass(frozen=True)
class PartialImportSelection:
    """The explicit, non-destructive subset of a workspace manifest import.

    ``target_ids`` maps package UUIDs to the stable IDs selected by the collision
    plan.  It includes kept conflicts so references to a kept destination remain
    valid when another selected item points to it.
    """

    included_source_ids: frozenset[str]
    target_ids: Mapping[UUID, UUID]
    solution_id: None = None


def filter_partial_manifest(manifest: Manifest, selection: PartialImportSelection) -> Manifest:
    """Keep only selected package entities; this function never implies deletion."""
    ids = selection.included_source_ids

    def selected(entries: Mapping[str, Any]) -> dict[str, Any]:
        # Manifest maps are keyed by an author-facing name in a few cases
        # (notably configs), so selection must be based on the entity UUID.
        return {key: entry for key, entry in entries.items() if entry.id in ids}

    selected_integrations = selected(manifest.integrations)
    selected_integration_ids = {entry.id for entry in selected_integrations.values()}
    # Connection instances require their root definition for shared schema
    # resolution. Include that parent rather than letting a bounded import
    # create a child whose values cannot be schema-linked.
    while True:
        missing_parent_ids = {
            entry.parent_integration_id
            for entry in selected_integrations.values()
            if entry.parent_integration_id
            and entry.parent_integration_id not in selected_integration_ids
        }
        if not missing_parent_ids:
            break
        parents = {
            key: entry
            for key, entry in manifest.integrations.items()
            if entry.id in missing_parent_ids
        }
        if len(parents) != len(missing_parent_ids):
            raise ValueError(
                "Selected integration instance references a root definition "
                "that is absent from the manifest"
            )
        selected_integrations.update(parents)
        selected_integration_ids.update(entry.id for entry in parents.values())

    return Manifest(
        organizations=[entry for entry in manifest.organizations if entry.id in ids],
        roles=[entry for entry in manifest.roles if entry.id in ids],
        workflows=selected(manifest.workflows), integrations=selected_integrations,
        configs=selected(manifest.configs), claims=selected(manifest.claims),
        policy_rules=selected(manifest.policy_rules), tables=selected(manifest.tables),
        file_policies=selected(manifest.file_policies), events=selected(manifest.events),
        forms=selected(manifest.forms), agents=selected(manifest.agents),
        apps=selected(manifest.apps), mcp_servers=selected(manifest.mcp_servers),
    )


def rewrite_manifest_references(
    manifest: Manifest, selection: PartialImportSelection,
    organization_id: UUID | None = None,
) -> Manifest:
    """Apply the planner's UUID map and restamp the scope.

    Environment bindings from an install must never leak into the workspace:
    organization stamps the import target scope (None = global content) and
    solution linkage plus raw role UUIDs are always stripped. Portable
    role_names survive for the workspace importer to merge afterwards.
    """
    id_map = {str(source): str(target) for source, target in selection.target_ids.items()}
    scope = str(organization_id) if organization_id is not None else None

    def rewrite(value: Any, *, field: str | None = None) -> Any:
        if isinstance(value, dict):
            # Dict-based manifest collections are normally UUID-keyed.  Rewriting
            # just the entry's ``id`` leaves a model whose key and identity
            # disagree, which breaks changed-id selection and downstream callers.
            rewritten = {
                id_map.get(key, key): rewrite(item, field=key)
                for key, item in value.items()
            }
            # Environment bindings from an install must never leak into _repo.
            if "organization_id" in rewritten:
                rewritten["organization_id"] = scope
            if "solution_id" in rewritten:
                rewritten["solution_id"] = None
            if "roles" in rewritten:
                rewritten["roles"] = []
            if "role_names" in rewritten:
                rewritten.pop("role_names")
            return rewritten
        if isinstance(value, list):
            return [rewrite(item, field=field) for item in value]
        if isinstance(value, str):
            return id_map.get(value, value)
        return value

    return Manifest.model_validate(rewrite(manifest.model_dump(mode="json", by_alias=True)))


def _load_file_policy_model() -> Any:
    from src.models.orm.file_metadata import FilePolicy

    return FilePolicy


# =============================================================================
# Manifest diff (pure in-memory comparison)
# =============================================================================


def _diff_and_collect(
    incoming: "Manifest", current: "Manifest",
) -> tuple[list[dict[str, str]], set[str]]:
    """Single-pass manifest comparison returning both display changes and changed IDs.

    Returns:
        (changes, changed_ids) where:
        - changes: list of dicts with keys action, entity_type, name, organization
        - changed_ids: set of entity IDs that differ (includes integration-cascade)
    """
    # Build org ID → name lookup from both manifests
    org_lookup: dict[str, str] = {}
    for org in incoming.organizations:
        org_lookup[org.id] = org.name
    for org in current.organizations:
        org_lookup.setdefault(org.id, org.name)

    # Build integration ID → name lookup for config display
    integ_lookup: dict[str, str] = {}
    for integ in incoming.integrations.values():
        integ_lookup[integ.id] = integ.name
    for integ in current.integrations.values():
        integ_lookup.setdefault(integ.id, integ.name)

    def _resolve_org(entity: object) -> str:
        oid = getattr(entity, "organization_id", None)
        if not oid:
            return "Global"
        return org_lookup.get(oid, oid) or "Global"

    changes: list[dict[str, str]] = []
    changed_ids: set[str] = set()
    changed_integration_ids: set[str] = set()

    # -- List-based entities (organizations, roles) --
    _diff_list_entities(
        incoming.organizations, current.organizations,
        "organizations", org_lookup, changes, changed_ids,
    )
    _diff_list_entities(
        incoming.roles, current.roles,
        "roles", org_lookup, changes, changed_ids,
    )

    # -- Dict-based entities --
    _DICT_ENTITY_TYPES: list[tuple[str, str]] = [
        ("workflows", "workflows"),
        ("integrations", "integrations"),
        ("configs", "configs"),
        ("claims", "claims"),
        ("policy_rules", "policy_rules"),
        ("tables", "tables"),
        ("file_policies", "file_policies"),
        ("events", "events"),
        ("forms", "forms"),
        ("agents", "agents"),
        ("apps", "apps"),
    ]

    for attr, entity_type in _DICT_ENTITY_TYPES:
        incoming_dict: dict = getattr(incoming, attr)
        current_dict: dict = getattr(current, attr)

        # Index by entity .id
        incoming_by_id = {v.id: v for v in incoming_dict.values()}
        current_by_id = {v.id: v for v in current_dict.values()}

        all_ids = set(incoming_by_id) | set(current_by_id)
        for eid in all_ids:
            inc = incoming_by_id.get(eid)
            cur = current_by_id.get(eid)

            if inc and not cur:
                action = "add"
                entity = inc
            elif cur and not inc:
                action = "delete"
                entity = cur
            else:
                assert inc is not None and cur is not None
                # Compare serialized form
                if inc.model_dump(mode="json", by_alias=True) == cur.model_dump(mode="json", by_alias=True):
                    continue  # No change
                action = "update"
                entity = inc

            changed_ids.add(eid)
            if attr == "integrations":
                changed_integration_ids.add(eid)

            # Resolve display name
            if entity_type == "configs":
                name = getattr(entity, "key", "") or str(eid)
                iid = getattr(entity, "integration_id", None)
                if iid and iid in integ_lookup:
                    name = f"{integ_lookup[iid]}/{name}"
            else:
                name = getattr(entity, "name", None) or getattr(entity, "function_name", None) or str(eid)

            changes.append({
                "id": eid,
                "action": action,
                "entity_type": entity_type,
                "name": name,
                "organization": _resolve_org(entity),
            })

    # When an integration changes, include all its dependent configs
    if changed_integration_ids:
        # Child instance import depends on the root-owned schema. Include its
        # parent whenever a child changes so the resolver always applies roots
        # before children in a filtered sync.
        for integ in incoming.integrations.values():
            if integ.id in changed_integration_ids and integ.parent_integration_id:
                changed_ids.add(integ.parent_integration_id)
        for mcfg in incoming.configs.values():
            if mcfg.integration_id in changed_integration_ids:
                changed_ids.add(mcfg.id)

    # Sort: entity_type, then action priority (add > update > delete), then name
    _ACTION_ORDER = {"add": 0, "update": 1, "delete": 2, "keep": 3}
    changes.sort(key=lambda c: (c["entity_type"], _ACTION_ORDER.get(c["action"], 9), c["name"]))

    return changes, changed_ids


def _diff_list_entities(
    incoming_list: list,
    current_list: list,
    entity_type: str,
    org_lookup: dict[str, str],
    changes: list[dict[str, str]],
    changed_ids: set[str] | None = None,
) -> None:
    """Diff list-based manifest entities (organizations, roles)."""
    incoming_by_id = {e.id: e for e in incoming_list}
    current_by_id = {e.id: e for e in current_list}

    for eid in set(incoming_by_id) | set(current_by_id):
        inc = incoming_by_id.get(eid)
        cur = current_by_id.get(eid)

        if inc and not cur:
            action = "add"
            entity = inc
        elif cur and not inc:
            action = "delete"
            entity = cur
        else:
            assert inc is not None and cur is not None
            if inc.model_dump(mode="json", by_alias=True) == cur.model_dump(mode="json", by_alias=True):
                continue
            action = "update"
            entity = inc

        if changed_ids is not None:
            changed_ids.add(eid)

        oid = getattr(entity, "organization_id", None)
        org = (org_lookup.get(oid, oid) or "Global") if oid else "Global"

        changes.append({
            "id": eid,
            "action": action,
            "entity_type": entity_type,
            "name": getattr(entity, "name", "") or str(eid),
            "organization": org,
        })


def _diff_manifests(incoming: "Manifest", current: "Manifest") -> list[dict[str, str]]:
    """Compare two Manifest objects and return entity-level changes."""
    changes, _ = _diff_and_collect(incoming, current)
    return changes


def _collect_changed_ids(incoming: "Manifest", current: "Manifest") -> set[str]:
    """Return the set of entity IDs that differ between two manifests."""
    _, ids = _diff_and_collect(incoming, current)
    return ids


# =============================================================================
# Inline-content helpers
# =============================================================================
#
# Form/agent content is now inlined under each entity's UUID in the manifest
# (see ManifestForm/ManifestAgent in api/bifrost/manifest.py). The indexers
# (FormIndexer, AgentIndexer) still parse YAML, so we synthesize the YAML
# bytes from the manifest entry to keep the indexer interface stable.
#
# Back-compat: if a manifest entry doesn't carry inline content but a
# companion .form.yaml / .agent.yaml exists, we still read it and emit a
# deprecation warning. This branch will be removed once all checked-in
# manifests have been regenerated.


_DEPRECATION_MSG_TEMPLATE = (
    "{kind} content in separate file is deprecated; "
    "regenerate with 'bifrost sync' to inline (path={path})"
)


def _form_has_inline_content(mform) -> bool:
    """Return True if the manifest form entry carries inline content."""
    return any(
        getattr(mform, attr, None) is not None
        for attr in (
            "description",
            "workflow_id",
            "launch_workflow_id",
            "default_launch_params",
            "allowed_query_params",
            "form_schema",
        )
    )


def _agent_has_inline_content(magent) -> bool:
    """Return True if the manifest agent entry carries inline content.

    ``system_prompt`` is required in the DB so its presence is the strongest
    signal that this entry was generated under the inline layout.
    """
    if getattr(magent, "system_prompt", None):
        return True
    return any(
        bool(getattr(magent, attr, None))
        for attr in (
            "description",
            "channels",
            "tool_ids",
            "delegated_agent_ids",
            "knowledge_sources",
            "system_tools",
            "mcp_connection_ids",
            "llm_profile",
            "llm_max_tokens",
        )
    )


def _form_content_from_manifest(mform) -> bytes:
    """Build the YAML bytes the FormIndexer expects from a manifest form entry."""
    from bifrost.manifest_codec import Destination

    data = mform.to_orm_values(Destination.GIT_SYNC).indexer_content
    return (yaml.dump(data, default_flow_style=False, sort_keys=True).rstrip() + "\n").encode("utf-8")


def _agent_content_from_manifest(magent) -> bytes:
    """Build the YAML bytes the AgentIndexer expects from a manifest agent entry."""
    from bifrost.manifest_codec import Destination

    data = magent.to_orm_values(Destination.GIT_SYNC).indexer_content
    return (yaml.dump(data, default_flow_style=False, sort_keys=True).rstrip() + "\n").encode("utf-8")


async def _resolve_form_content(
    mform,
    read_fn: "Callable[[str], Awaitable[bytes | None]]",
) -> bytes | None:
    """Return YAML bytes for a manifest form entry.

    Prefers inline content; falls back to ``mform.path`` companion file with a
    deprecation warning (back-compat for manifests written before the inline
    rollout). Returns ``None`` if neither source is available.
    """
    if _form_has_inline_content(mform):
        return _form_content_from_manifest(mform)
    if mform.path:
        content = await read_fn(mform.path)
        if content is not None:
            logger.warning(_DEPRECATION_MSG_TEMPLATE.format(kind="Form", path=mform.path))
            return content
    return None


async def _resolve_agent_content(
    magent,
    read_fn: "Callable[[str], Awaitable[bytes | None]]",
) -> bytes | None:
    """Return YAML bytes for a manifest agent entry.

    Prefers inline content; falls back to ``magent.path`` companion file with a
    deprecation warning. Returns ``None`` if neither source is available.
    """
    if _agent_has_inline_content(magent):
        return _agent_content_from_manifest(magent)
    if magent.path:
        content = await read_fn(magent.path)
        if content is not None:
            logger.warning(_DEPRECATION_MSG_TEMPLATE.format(kind="Agent", path=magent.path))
            return content
    return None


# =============================================================================
# Cross-environment rebinding helpers
# =============================================================================


async def _resolve_role_names(
    db: AsyncSession,
    names: list[str],
    *,
    create_missing: bool = False,
    created_out: set[str] | None = None,
) -> list[str]:
    """Resolve role display names to UUID strings against the target DB.

    Returned list preserves input order.

    ``create_missing`` controls the unknown-name behavior:

    * ``False`` (default, e.g. git-sync): fail loud — the role must already
      exist in the target env.
    * ``True`` (Solution install/deploy): auto-create any missing role as a
      GLOBAL, empty role (no permissions, no members) and use it. An empty role
      grants nobody anything until the operator assigns members, so this can't
      expose anything; it just removes the "create every referenced role by
      hand first" papercut. Created names are added to ``created_out`` (when
      provided) so the caller can surface "created N new roles" — which also
      makes a typo'd manifest role name visible rather than silently absorbed.
    """
    from src.models.orm.users import Role

    if not names:
        return []
    result = await db.execute(select(Role.id, Role.name).where(Role.name.in_(list(set(names)))))
    by_name: dict[str, str] = {row[1]: str(row[0]) for row in result.all()}
    resolved: list[str] = []
    for name in names:
        role_id = by_name.get(name)
        if role_id is None:
            if not create_missing:
                raise ValueError(f"unknown role: {name} — create it first in the target env.")
            # Auto-create a global, empty role (grants nothing until assigned).
            role = Role(name=name, created_by="solution-install")
            db.add(role)
            await db.flush()
            role_id = str(role.id)
            by_name[name] = role_id  # dedupe within this call (same name twice)
            if created_out is not None:
                created_out.add(name)
        resolved.append(role_id)
    return resolved


# =============================================================================
# Manifest Resolver
# =============================================================================


class ManifestResolver:
    """Resolves manifest entities into database operations.

    Extracted from GitHubSyncService to allow standalone manifest import
    without git dependencies. Only requires a database session.
    """

    def __init__(self, db: AsyncSession):
        self.db = db
        # Cache identities for standalone Config rows touched by this import.
        # The caller invalidates them after commit.
        self.config_scopes_touched: set[str | None] = set()
        self.table_policy_changes: set[str] = set()
        self._skip_role_sync = False
        # Target scope for workspace-partial lookups (None = global). Set only
        # for the duration of plan_partial_import.
        self._workspace_organization_id: UUID | None = None

    def _workspace_scope_clause(self, column):
        """Match the workspace-partial target scope (exact org, or IS NULL)."""
        if self._workspace_organization_id is None:
            return column.is_(None)
        return column == self._workspace_organization_id

    async def _prefetch_existing_entities(self) -> dict:
        """Prefetch all existing entity IDs/natural-keys in bulk queries.

        Returns a cache dict that _resolve_* methods use for O(1) lookups
        instead of per-entity SELECT queries.

        Cache invariant
        ---------------
        All caches are keyed on parent UUIDs **as of prefetch time**. When a
        resolver rewrites an entity's primary key in the same transaction
        (cross-env id sync via the existing-by-name path), Postgres FK ON
        UPDATE CASCADE migrates dependents to the new id, but the cache is
        still keyed on the old id. The resolver responsible for the rewrite
        MUST refresh / rekey any dependent caches before subsequent reads —
        otherwise downstream lookups miss and fall through to INSERT, which
        collides with the cascade-migrated rows. See `_resolve_integration`
        for the canonical pattern and issue #148 for the original incident.
        """
        from src.models.orm.applications import Application
        from src.models.orm.config import Config
        from src.models.orm.custom_claims import CustomClaim
        from src.models.orm.integrations import (
            Integration,
            IntegrationConfigSchema,
            IntegrationMapping,
        )
        from src.models.orm.organizations import Organization
        from src.models.orm.tables import Table
        from src.models.orm.users import Role, User
        from src.models.orm.workflows import Workflow

        # Lookups for entities a Solution can own (workflows, apps, tables,
        # policy rules, claims) only see workspace rows (solution_id IS NULL).
        # Solution-owned rows have exactly one writer, the Solution deploy; a
        # workspace manifest entry that shares a Solution row's natural key must
        # never re-key or overwrite it.
        cache: dict = {}

        # Organizations: {id} set + {name: id} dict
        org_result = await self.db.execute(select(Organization.id, Organization.name))
        cache["org_ids"] = set()
        cache["org_by_name"] = {}
        cache["org_name_by_id"] = {}
        for row in org_result.all():
            cache["org_ids"].add(row[0])
            cache["org_by_name"][row[1]] = row[0]
            cache["org_name_by_id"][row[0]] = row[1]

        # Roles: {id} set + {name: id} dict
        role_result = await self.db.execute(select(Role.id, Role.name))
        cache["role_ids"] = set()
        cache["role_by_name"] = {}
        for row in role_result.all():
            cache["role_ids"].add(row[0])
            cache["role_by_name"][row[1]] = row[0]

        # Workflows: {(path, function_name): id} + {id} set
        wf_result = await self.db.execute(
            select(Workflow.id, Workflow.path, Workflow.function_name)
            .where(Workflow.solution_id.is_(None))
        )
        cache["wf_ids"] = set()
        cache["wf_by_natural"] = {}
        for row in wf_result.all():
            cache["wf_ids"].add(row[0])
            if row[1] and row[2]:
                cache["wf_by_natural"][(row[1], row[2])] = row[0]
        # Identities workflows run unattended as: {workflow id: identity}
        identity_result = await self.db.execute(
            select(Workflow.id, User).join(User, User.id == Workflow.run_identity_id)
        )
        cache["wf_run_identity"] = {row[0]: row[1] for row in identity_result.all()}

        # Integrations: roots resolve by public name; instances by their root
        # definition + stable key. Child ``name`` is an internal unique value
        # and is deliberately never a portability natural key.
        integ_result = await self.db.execute(
            select(
                Integration.id,
                Integration.name,
                Integration.parent_integration_id,
                Integration.instance_key,
            ).where(Integration.is_deleted.is_(False))
        )
        cache["integ_ids"] = set()
        cache["integ_by_name"] = {}
        cache["integ_by_parent_key"] = {}
        cache["integ_definition_id"] = {}
        for row in integ_result.all():
            cache["integ_ids"].add(row[0])
            if row[2] is None:
                cache["integ_by_name"][row[1]] = row[0]
                cache["integ_definition_id"][row[0]] = row[0]
            else:
                cache["integ_by_parent_key"][(row[2], row[3])] = row[0]
                cache["integ_definition_id"][row[0]] = row[2]

        # IntegrationConfigSchema: {integ_id: {key: schema_obj}}
        cs_result = await self.db.execute(select(IntegrationConfigSchema))
        cache["integ_cs"] = {}
        for cs in cs_result.scalars().all():
            cache["integ_cs"].setdefault(cs.integration_id, {})[cs.key] = cs

        # IntegrationMapping: {integ_id: {org_id_str: mapping_obj}}
        im_result = await self.db.execute(select(IntegrationMapping))
        cache["integ_mappings"] = {}
        for m in im_result.scalars().all():
            org_key = str(m.organization_id) if m.organization_id else None
            cache["integ_mappings"].setdefault(m.integration_id, {})[org_key] = m

        # Apps: {slug: id}
        app_result = await self.db.execute(
            select(Application.id, Application.slug)
            .where(Application.solution_id.is_(None))
        )
        cache["app_by_slug"] = {}
        for row in app_result.all():
            cache["app_by_slug"][row[1]] = row[0]

        # Tables: {(name, org_id): id} + {id} set
        table_result = await self.db.execute(
            select(Table.id, Table.name, Table.organization_id)
            .where(Table.solution_id.is_(None))
        )
        cache["table_ids"] = set()
        cache["table_by_natural"] = {}
        for row in table_result.all():
            cache["table_ids"].add(row[0])
            cache["table_by_natural"][(row[1], row[2])] = row[0]

        # File policies: {(org_id, location, path, solution_id): id} + {id} set.
        # solution_id is part of the natural key because a solution policy and an
        # org policy may share the same (org, location, path) prefix (Task 14
        # partial-unique indexes are solution_id-aware).  Without it the cache
        # lookup would corrupt the wrong row when both tiers coexist.
        cache["file_policy_ids"] = set()
        cache["file_policy_by_natural"] = {}
        FilePolicy = _load_file_policy_model()
        fp_result = await self.db.execute(
            select(
                FilePolicy.id,
                FilePolicy.organization_id,
                FilePolicy.location,
                FilePolicy.path,
                FilePolicy.solution_id,
            )
        )
        for row in fp_result.all():
            cache["file_policy_ids"].add(row[0])
            cache["file_policy_by_natural"][(row[1], row[2], row[3], row[4])] = row[0]

        # Configs: {(key, integ_id, org_id): (id, value, config_schema_id, config_type)}
        cfg_result = await self.db.execute(
            select(
                Config.id,
                Config.key,
                Config.integration_id,
                Config.organization_id,
                Config.value,
                Config.config_schema_id,
                Config.config_type,
            )
        )
        cache["config_by_natural"] = {}
        cache["standalone_config_scopes"] = {}
        for row in cfg_result.all():
            cache["config_by_natural"][(row[1], row[2], row[3])] = (row[0], row[4], row[5], row[6])
            if row[2] is None:
                cache["standalone_config_scopes"][row[0]] = (
                    str(row[3]) if row[3] is not None else None
                )

        # Policy rules: {(name, domain, org_id): id} + {id} set
        from src.models.orm.policy_rule import PolicyRule as PolicyRuleOrm
        pr_result = await self.db.execute(
            select(PolicyRuleOrm.id, PolicyRuleOrm.name, PolicyRuleOrm.domain, PolicyRuleOrm.organization_id)
            .where(PolicyRuleOrm.solution_id.is_(None))
        )
        cache["policy_rule_ids"] = set()
        cache["policy_rule_by_natural"] = {}
        for row in pr_result.all():
            cache["policy_rule_ids"].add(row[0])
            cache["policy_rule_by_natural"][(row[1], row[2], row[3])] = row[0]

        # Custom Claims: {(name, org_id): id} + {id} set
        claim_result = await self.db.execute(
            select(CustomClaim.id, CustomClaim.name, CustomClaim.organization_id)
            .where(CustomClaim.solution_id.is_(None))
        )
        cache["claim_ids"] = set()
        cache["claim_by_natural"] = {}
        for row in claim_result.all():
            cache["claim_ids"].add(row[0])
            cache["claim_by_natural"][(row[1], row[2])] = row[0]

        return cache

    async def _apply_ops(
        self,
        ops: "list[SyncOp]",
        all_ops: "list[SyncOp]",
        *,
        dry_run: bool,
        existing_ids: "set[str] | frozenset[str]",
    ) -> None:
        """Execute (or, in dry-run, stamp) a batch of resolved ops.

        In dry-run mode each ``Upsert`` is marked ``"updated"`` when its id is
        already present in ``existing_ids`` (the prefetched id-set for that
        entity type) and ``"inserted"`` otherwise — entities with no cache pass
        an empty ``existing_ids`` so everything reads as ``"inserted"``. Outside
        dry-run the ops execute against the session. All ops are appended to
        ``all_ops`` for the caller's change-tracking either way.
        """
        from src.services.sync_ops import Upsert

        for op in ops:
            if dry_run:
                if isinstance(op, Upsert):
                    op.action_taken = "updated" if op.id in existing_ids else "inserted"
            else:
                await op.execute(self.db)
        all_ops.extend(ops)

    async def plan_import(
        self,
        manifest: "Manifest",
        work_dir: Path | None = None,
        progress_fn=None,
        repo: "RepoStorage | None" = None,
        dry_run: bool = False,
        changed_ids: set[str] | None = None,
        sidecar_content: Any = None,
        install_id: "UUID | None" = None,
        sync_app_previews: bool = True,
    ) -> "list[SyncOp]":
        """Build and execute SyncOps for importing a manifest (entities only).

        Resolves and immediately executes ops in dependency order.
        Uses prefetch cache to minimize per-entity DB lookups.
        Deletions are handled separately by _delete_removed_entities / _resolve_deletions.
        Indexer side-effects (WorkflowIndexer, FormIndexer, AgentIndexer) remain
        in _import_all_entities.

        File reads use either ``repo`` (direct S3 via RepoStorage) or
        ``work_dir`` (local filesystem).  At least one must be provided for
        entities that reference source files (workflows, forms, agents).

        ``sidecar_content`` (optional): a decoded ``SolutionContent`` instance
        carrying the encrypted file bytes.  When provided alongside
        ``install_id``, solution files in ``manifest.solution_files`` are
        written via ``_resolve_solution_files`` after entity resolution.
        Import is fail-closed: a manifest index entry with no matching sidecar
        bytes raises before any file is written.

        Import order:
        0a. Organizations (no deps)
        0b. Roles (no deps)
        1.  Workflows (refs org_id)
        2.  Integrations (refs workflow UUIDs for data_provider)
        3.  Configs (refs integration + org UUIDs)
        4.  Apps (refs org UUIDs)
        5.  Tables (refs org + app UUIDs)
        6.  Event Sources + Subscriptions (refs integration + workflow UUIDs)
        7.  Forms (refs workflow + org UUIDs) — metadata only
        8.  Agents (refs workflow + org UUIDs) — metadata only
        N.  Solution files (bytes from sidecar, AFTER entities, BEFORE finalize)

        Returns the collected ops for callers that want to inspect them
        (e.g. for entity change tracking or dry-run analysis).
        """
        from src.services.sync_ops import SyncOp  # noqa: F401

        if not work_dir and not repo:
            raise ValueError("plan_import requires either work_dir or repo")

        _validate_manifest_paths_or_raise(manifest)

        # Source must be accepted before this importer creates a DB operation.
        # This reads bytes only; it never imports submitted Python.
        for workflow in manifest.workflows.values():
            if work_dir:
                source = _read_confined_worktree_source(work_dir, workflow.path)
                if source is not None:
                    validate_python_decorators(source, path=workflow.path)
            elif repo:
                source = await repo.read(workflow.path)
                if source is not None:
                    try:
                        decoded = source.decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise DefinitionValidationError([
                            DefinitionIssue(
                                path=workflow.path,
                                location=(),
                                code="invalid_python",
                                message="Python source must be valid UTF-8.",
                            )
                        ]) from exc
                    validate_python_decorators(decoded, path=workflow.path)

        all_ops: list[SyncOp] = []

        # Helpers: abstract file reads over repo (S3) or work_dir (filesystem)
        async def _file_exists(path: str) -> bool:
            if repo:
                return await repo.exists(path)
            elif work_dir:
                return _confined_worktree_entry(work_dir, path) is not None
            return False

        async def _file_read(path: str) -> bytes | None:
            if repo:
                try:
                    return await repo.read(path)
                except Exception:
                    return None
            elif work_dir:
                return _read_confined_worktree_bytes(work_dir, path)
            return None

        # Count total entities for progress tracking
        if changed_ids is not None:
            total = sum(1 for morg in manifest.organizations if morg.id in changed_ids)
            total += sum(1 for mrole in manifest.roles if mrole.id in changed_ids)
            total += sum(1 for mwf in manifest.workflows.values() if mwf.id in changed_ids)
            total += sum(1 for minteg in manifest.integrations.values() if minteg.id in changed_ids)
            total += sum(1 for mcfg in manifest.configs.values() if mcfg.id in changed_ids)
            total += sum(1 for mclaim in manifest.claims.values() if mclaim.id in changed_ids)
            total += sum(1 for mrule in manifest.policy_rules.values() if mrule.id in changed_ids)
            total += sum(1 for mapp in manifest.apps.values() if mapp.id in changed_ids)
            total += sum(1 for mtable in manifest.tables.values() if mtable.id in changed_ids)
            total += sum(1 for mfp in manifest.file_policies.values() if mfp.id in changed_ids)
            total += sum(1 for mes in manifest.events.values() if mes.id in changed_ids)
            total += sum(1 for mform in manifest.forms.values() if mform.id in changed_ids)
            total += sum(1 for magent in manifest.agents.values() if magent.id in changed_ids)
        else:
            total = (len(manifest.organizations) + len(manifest.roles)
                     + len(manifest.workflows) + len(manifest.integrations)
                     + len(manifest.configs) + len(manifest.claims) + len(manifest.apps)
                     + len(manifest.policy_rules) + len(manifest.tables) + len(manifest.file_policies)
                     + len(manifest.events)
                     + len(manifest.forms) + len(manifest.agents))
        current = 0

        async def _prog(msg: str) -> None:
            nonlocal current
            current += 1
            if progress_fn:
                await progress_fn(msg, current, total)

        # Prefetch all existing entities for O(1) lookups
        cache = await self._prefetch_existing_entities()

        # 0a. Resolve organizations (no deps) — execute immediately
        org_ops: list[SyncOp] = []
        for morg in manifest.organizations:
            if changed_ids is not None and morg.id not in changed_ids:
                continue
            await _prog(f"Importing organization: {morg.name}")
            org_ops.extend(self._resolve_organization(morg, cache))
        await self._apply_ops(org_ops, all_ops, dry_run=dry_run, existing_ids=cache.get("org_ids", set()))
        if not dry_run:
            await self._ensure_default_identities(org_ops)

        # 0b. Resolve roles (no deps) — execute immediately
        role_ops: list[SyncOp] = []
        for mrole in manifest.roles:
            if changed_ids is not None and mrole.id not in changed_ids:
                continue
            await _prog(f"Importing role: {mrole.name}")
            role_ops.extend(self._resolve_role(mrole, cache))
        await self._apply_ops(role_ops, all_ops, dry_run=dry_run, existing_ids=cache.get("role_ids", set()))

        # 1. Resolve workflows — execute immediately
        # Track which workflow IDs were actually imported (file exists in repo/disk)
        imported_wf_ids: set[str] = set()
        for key, mwf in manifest.workflows.items():
            if changed_ids is not None and mwf.id not in changed_ids:
                imported_wf_ids.add(mwf.id)  # Still track as present for event source refs
                continue
            if await _file_exists(mwf.path):
                # Execution resolves a workflow by ``function_name`` (service.py /
                # module_loader.py both match the Python def name, not the display
                # name), so the DB ``name`` is identity/display only. Write it the
                # way registration does: the manifest's declared name, else the
                # dict key, as the INITIAL value. ``_resolve_workflow`` sets it
                # only when the DB row's name is unset — it never overwrites a
                # UI/CLI rename (matching the indexer's source-of-truth rule).
                resolved_name = mwf.name or key
                await _prog(f"Importing workflow: {resolved_name}")
                wf_ops = self._resolve_workflow(resolved_name, mwf, cache)
                await self._apply_ops(wf_ops, all_ops, dry_run=dry_run, existing_ids=cache.get("wf_ids", set()))
                imported_wf_ids.add(mwf.id)

        # 2. Resolve integrations (with config_schema, oauth_provider, mappings).
        # Roots must be present before instances because config schema lives on
        # the root while each instance owns its Config values.
        integration_entries = sorted(
            manifest.integrations.items(),
            key=lambda item: (
                item[1].parent_integration_id is not None,
                item[1].name,
                item[1].instance_key,
            ),
        )
        for key, minteg in integration_entries:
            if changed_ids is not None and minteg.id not in changed_ids:
                continue
            if minteg.parent_integration_id and (
                minteg.parent_integration_id not in {
                    entry.id for _entry_key, entry in integration_entries
                    if changed_ids is None or entry.id in changed_ids
                }
                and UUID(minteg.parent_integration_id) not in cache["integ_ids"]
            ):
                raise ValueError(
                    f"Integration instance {minteg.id} requires root definition "
                    f"{minteg.parent_integration_id} in this import selection"
                )
            await _prog(f"Importing integration: {minteg.name or key}")
            integ_ops = await self._resolve_integration(minteg.name or key, minteg, cache)
            await self._apply_ops(integ_ops, all_ops, dry_run=dry_run, existing_ids=cache.get("integ_ids", set()))

        # 3. Resolve configs
        _config_id_set = {v[0] for v in cache.get("config_by_natural", {}).values()}
        for _config_key, mcfg in manifest.configs.items():
            if changed_ids is not None and mcfg.id not in changed_ids:
                continue
            cfg_ops = self._resolve_config(mcfg, cache)
            await self._apply_ops(cfg_ops, all_ops, dry_run=dry_run, existing_ids=_config_id_set)

        # 4. Resolve apps (before tables — tables ref application_id)
        _app_id_set = set(cache.get("app_by_slug", {}).values())
        for _app_name, mapp in manifest.apps.items():
            if changed_ids is not None and mapp.id not in changed_ids:
                continue
            await _prog(f"Importing app: {mapp.name}")
            app_ops = self._resolve_app(mapp, cache)
            await self._apply_ops(app_ops, all_ops, dry_run=dry_run, existing_ids=_app_id_set)

            # Compile source files from _repo/ into _apps/{id}/preview/.
            # Workspace Git sync defers this until its Git and _repo
            # publication has succeeded.
            if not dry_run and sync_app_previews:
                try:
                    from src.services.app_storage import AppStorageService

                    _synced, errors = await AppStorageService().sync_preview_compiled(
                        mapp.id, mapp.path,
                    )
                    if errors:
                        logger.warning(f"App {mapp.name} compile warnings: {errors}")
                except Exception as e:
                    logger.warning(f"Preview sync failed for app {mapp.name}: {e}")

        # 5. Resolve policy rules (MUST run before tables + file policies so refs resolve)
        for key, mrule in manifest.policy_rules.items():
            if changed_ids is not None and mrule.id not in changed_ids:
                continue
            await _prog(f"Importing policy rule: {mrule.domain}/{mrule.name}")
            rule_ops = self._resolve_policy_rule(mrule, cache)
            await self._apply_ops(rule_ops, all_ops, dry_run=dry_run, existing_ids=cache.get("policy_rule_ids", set()))

        # 6. Resolve tables (refs org + app UUIDs)
        for key, mtable in manifest.tables.items():
            if changed_ids is not None and mtable.id not in changed_ids:
                continue
            await _prog(f"Importing table: {mtable.name or key}")
            table_ops = await self._resolve_table(mtable.name or key, mtable, cache)
            await self._apply_ops(table_ops, all_ops, dry_run=dry_run, existing_ids=cache.get("table_ids", set()))

        # 8. Resolve file policies (refs org)
        for key, mfp in manifest.file_policies.items():
            if changed_ids is not None and mfp.id not in changed_ids:
                continue
            await _prog(f"Importing file policy: {mfp.location}/{mfp.path or key}")
            fp_ops = await self._resolve_file_policy(mfp, cache)
            await self._apply_ops(
                fp_ops,
                all_ops,
                dry_run=dry_run,
                existing_ids=cache.get("file_policy_ids", set()),
            )

        # 9. Resolve custom claims (refs org + source table by name)
        for key, mclaim in manifest.claims.items():
            if changed_ids is not None and mclaim.id not in changed_ids:
                continue
            await _prog(f"Importing custom claim: {mclaim.name or key}")
            claim_ops = await self._resolve_custom_claim(mclaim.name or key, mclaim, cache)
            await self._apply_ops(claim_ops, all_ops, dry_run=dry_run, existing_ids=cache.get("claim_ids", set()))

        # 8. Resolve event sources + subscriptions
        for key, mes in manifest.events.items():
            if changed_ids is not None and mes.id not in changed_ids:
                continue
            await _prog(f"Importing event source: {mes.name or key}")
            es_ops = await self._resolve_event_source(mes.name or key, mes, imported_wf_ids)
            # No event-source cache; everything reads as "inserted".
            await self._apply_ops(es_ops, all_ops, dry_run=dry_run, existing_ids=frozenset())

        # 9. Resolve forms (metadata ops only — indexer called in _import_all_entities)
        for _form_name, mform in manifest.forms.items():
            if changed_ids is not None and mform.id not in changed_ids:
                continue
            content = await _resolve_form_content(mform, _file_read)
            if content is not None:
                await _prog(f"Importing form: {mform.name}")
                form_ops = self._resolve_form(mform, content)
                # No form cache; everything reads as "inserted".
                await self._apply_ops(form_ops, all_ops, dry_run=dry_run, existing_ids=frozenset())

        # 9. Resolve agents (metadata ops only — indexer called in _import_all_entities)
        for _agent_name, magent in manifest.agents.items():
            if changed_ids is not None and magent.id not in changed_ids:
                continue
            content = await _resolve_agent_content(magent, _file_read)
            if content is not None:
                await _prog(f"Importing agent: {magent.name}")
                agent_ops = self._resolve_agent(magent, content)
                # No agent cache; everything reads as "inserted".
                await self._apply_ops(agent_ops, all_ops, dry_run=dry_run, existing_ids=frozenset())

        # 10. Resolve MCP servers (with nested connections + tools)
        imported_server_ids: set[str] = set()
        for server_key, mserver in manifest.mcp_servers.items():
            if changed_ids is not None and mserver.id not in changed_ids:
                imported_server_ids.add(mserver.id)
                continue
            await _prog(f"Importing MCP server: {mserver.name or server_key}")
            if not dry_run:
                await self._resolve_mcp_server(
                    mserver.name or server_key, mserver
                )
            imported_server_ids.add(mserver.id)

            for conn_id, mconn in mserver.connections.items():
                if changed_ids is not None and conn_id not in changed_ids:
                    continue
                if not dry_run:
                    await self._resolve_mcp_connection(
                        conn_id, mconn, imported_server_ids, server_id=mserver.id
                    )

        # N. Resolve solution file declarations and sidecars — AFTER entities,
        # BEFORE finalize.
        # Declarations persist for any install-targeted import. File bytes only
        # restore when sidecar_content is present (full-backup import path).
        # Git-sync callers pass no install_id here, so this is a no-op for
        # normal workspace imports.
        if install_id is not None and not dry_run:
            await self._resolve_file_locations(manifest, install_id=install_id)
            await self._resolve_solution_files(
                manifest, install_id=install_id, sidecar_content=sidecar_content
            )

        return all_ops

    async def plan_partial_import(
        self,
        manifest: "Manifest",
        *,
        selection: PartialImportSelection,
        work_dir: Path,
        progress_fn=None,
        organization_id: UUID | None = None,
    ) -> "list[SyncOp]":
        """Apply a selected workspace bundle subset without a stale-row sweep.

        This intentionally does not delegate to a convenience full-sync method:
        those methods pair entity import with ``_resolve_deletions``.  A package
        import is additive/explicit-replace only, so absent package entities must
        remain untouched.

        ``organization_id`` scopes definitions to the import target (None =
        global). A reviewed workflow or app collision may move an unattached
        row between scopes while preserving its identity.
        """
        selected = filter_partial_manifest(manifest, selection)
        rewritten = rewrite_manifest_references(
            selected, selection, organization_id=organization_id,
        )
        changed_ids = {
            entity.id
            for collection in (
                rewritten.workflows, rewritten.integrations, rewritten.configs,
                rewritten.claims, rewritten.policy_rules, rewritten.tables,
                rewritten.file_policies, rewritten.events, rewritten.forms,
                rewritten.agents, rewritten.apps, rewritten.mcp_servers,
            )
            for entity in collection.values()
        }
        self._skip_role_sync = True
        self._workspace_organization_id = organization_id
        try:
            ops = await self.plan_import(
                rewritten, work_dir=work_dir, progress_fn=progress_fn,
                changed_ids=changed_ids, install_id=None,
            )
        finally:
            self._skip_role_sync = False
            self._workspace_organization_id = None

        async def read_workspace(path: str) -> bytes | None:
            return _read_confined_worktree_bytes(work_dir, path)

        # Unlike full git sync, this bounded entry point owns its indexer phase.
        await self._index_workflows_from_manifest(rewritten, read_workspace, changed_ids)
        await self._index_forms_from_manifest(rewritten, read_workspace, changed_ids)
        await self._index_agents_from_manifest(rewritten, read_workspace, changed_ids)
        return ops

    async def _index_forms_from_manifest(
        self,
        manifest: "Manifest",
        read_fn: "Callable[[str], Awaitable[bytes | None]]",
        changed_ids: "set[str] | None" = None,
    ) -> dict[str, str]:
        """Run FormIndexer for each form in the manifest.

        Args:
            manifest: Parsed manifest with form entries
            read_fn: Async callable that reads a file path, returning bytes or None
            changed_ids: If set, only process forms whose ID is in this set

        Returns:
            Dict of {path: modified_content} for forms whose data changed during ref resolution.
        """
        from sqlalchemy import update as sa_update
        from src.models.orm.forms import Form
        from src.services.file_storage.indexers.form import FormIndexer

        form_indexer = FormIndexer(self.db)
        modified: dict[str, str] = {}

        for _form_name, mform in manifest.forms.items():
            if changed_ids is not None and mform.id not in changed_ids:
                continue
            content_bytes = await _resolve_form_content(mform, read_fn)
            if content_bytes is None:
                continue
            original_data = yaml.safe_load(content_bytes.decode("utf-8"))
            if not original_data:
                continue
            data = dict(original_data)
            data["id"] = mform.id
            await self._resolve_ref_field(data, "workflow_id")
            await self._resolve_ref_field(data, "launch_workflow_id")
            updated_content = (yaml.dump(data, default_flow_style=False, sort_keys=True).rstrip() + "\n").encode("utf-8")
            await form_indexer.index_form(f"forms/{mform.id}.form.yaml", updated_content)

            # Only echo back to ``modified`` when the source was a companion
            # file that needed ref-resolution rewrites (back-compat path).
            # Inline content is regenerated from the DB on the next manifest
            # write, so there is nothing to echo back to disk.
            if mform.path and data != original_data and not _form_has_inline_content(mform):
                modified[mform.path] = updated_content.decode("utf-8")

            # Post-indexer: update org_id and access_level
            org_id_uuid = UUID(mform.organization_id) if mform.organization_id else None
            form_id_uuid = UUID(mform.id)
            post_values: dict = {}
            if org_id_uuid:
                post_values["organization_id"] = org_id_uuid
            if mform.access_level is not None:
                post_values["access_level"] = mform.access_level
            if post_values:
                post_values["updated_at"] = datetime.now(timezone.utc)
                await self.db.execute(
                    sa_update(Form).where(Form.id == form_id_uuid).values(**post_values)
                )

        return modified

    async def _index_workflows_from_manifest(
        self,
        manifest: "Manifest",
        read_fn: "Callable[[str], Awaitable[bytes | None]]",
        changed_ids: "set[str] | None" = None,
    ) -> None:
        """Run WorkflowIndexer for each workflow in the manifest.

        After plan_import creates/updates workflow DB records, this re-runs the
        AST-based indexer so that parameters_schema (and other code-derived
        fields) are populated.  Without this, workflows imported from the
        manifest would have an empty parameters_schema because the indexer
        skipped them during file-write (the DB record didn't exist yet).

        Args:
            manifest: Parsed manifest with workflow entries
            read_fn: Async callable that reads a file path, returning bytes or None
            changed_ids: If set, only process workflows whose ID is in this set
        """
        from src.services.file_storage.indexers.workflow import WorkflowIndexer

        indexer = WorkflowIndexer(self.db)

        for _wf_name, mworkflow in manifest.workflows.items():
            if changed_ids is not None and mworkflow.id not in changed_ids:
                continue
            content = await read_fn(mworkflow.path)
            if content is not None:
                await indexer.index_python_file(mworkflow.path, content)

        await self.db.flush()

    async def _index_agents_from_manifest(
        self,
        manifest: "Manifest",
        read_fn: "Callable[[str], Awaitable[bytes | None]]",
        changed_ids: "set[str] | None" = None,
    ) -> dict[str, str]:
        """Run AgentIndexer for each agent in the manifest.

        Args:
            manifest: Parsed manifest with agent entries
            read_fn: Async callable that reads a file path, returning bytes or None
            changed_ids: If set, only process agents whose ID is in this set

        Returns:
            Dict of {path: modified_content} for agents whose data changed during ref resolution.
        """
        from sqlalchemy import update as sa_update
        from src.models.orm.agents import Agent
        from src.services.file_storage.indexers.agent import AgentIndexer

        agent_indexer = AgentIndexer(self.db)
        modified: dict[str, str] = {}

        for _agent_name, magent in manifest.agents.items():
            if changed_ids is not None and magent.id not in changed_ids:
                continue
            content_bytes = await _resolve_agent_content(magent, read_fn)
            if content_bytes is None:
                continue
            original_data = yaml.safe_load(content_bytes.decode("utf-8"))
            if not original_data:
                continue
            data = dict(original_data)
            data["id"] = magent.id
            await self._resolve_ref_field(data, "tool_ids")
            if "tools" in data and "tool_ids" not in data:
                await self._resolve_ref_field(data, "tools")
            updated_content = (yaml.dump(data, default_flow_style=False, sort_keys=True).rstrip() + "\n").encode("utf-8")
            await agent_indexer.index_agent(f"agents/{magent.id}.agent.yaml", updated_content)

            # Only echo back to ``modified`` when the source was a companion
            # file that needed ref-resolution rewrites (back-compat path).
            if magent.path and data != original_data and not _agent_has_inline_content(magent):
                modified[magent.path] = updated_content.decode("utf-8")

            # Post-indexer: update org_id and access_level
            org_id_uuid = UUID(magent.organization_id) if magent.organization_id else None
            agent_id_uuid = UUID(magent.id)
            post_values: dict = {}
            if org_id_uuid:
                post_values["organization_id"] = org_id_uuid
            if magent.access_level:
                post_values["access_level"] = magent.access_level
            if post_values:
                post_values["updated_at"] = datetime.now(timezone.utc)
                await self.db.execute(
                    sa_update(Agent).where(Agent.id == agent_id_uuid).values(**post_values)
                )

            # Sync MCP connection grants. The manifest carries the grants
            # the agent had at export time; round-trip is byte-stable
            # because the IDs are sorted in the serializer. The manifest
            # cannot create connections; an absent or cross-org reference is
            # rejected by the repository before it can change existing grants.
            mcp_ids = list(getattr(magent, "mcp_connection_ids", None) or [])
            if mcp_ids or _agent_has_inline_content(magent):
                from src.repositories.agents import AgentRepository

                repo = AgentRepository(
                    session=self.db,
                    org_id=org_id_uuid,
                    user_id=None,
                )
                try:
                    parsed_ids = [UUID(cid) for cid in mcp_ids]
                except ValueError:
                    logger.warning(
                        "Invalid MCP connection UUID in manifest for agent %s",
                        magent.id,
                    )
                    parsed_ids = []
                # ``granted_by=None`` flags the grant as system-driven so
                # the audit log distinguishes manifest sync from explicit
                # admin grants.
                await repo.set_trusted_manifest_mcp_connection_grants(
                    agent_id_uuid,
                    parsed_ids,
                    granted_by=None,
                )

        return modified

    async def _ensure_default_identities(self, org_ops: "list[SyncOp]") -> None:
        """Every imported organization has its default identity, like one created through the API."""
        from shared.identities import ensure_default_identity
        from src.models.orm.organizations import Organization

        for op in org_ops:
            organization = await self.db.get(Organization, op.id)
            if organization is not None:
                await ensure_default_identity(self.db, organization)

    def _resolve_organization(self, morg, cache: dict) -> "list[SyncOp]":
        """Resolve an organization from manifest into SyncOps.

        ID-first, name-fallback upsert strategy using prefetch cache.
        Returns ops list without executing.
        """
        from uuid import UUID

        from bifrost.manifest_codec import Destination

        from src.models.orm.organizations import Organization
        from src.services.sync_ops import SyncOp, Upsert  # noqa: F401

        org_id = UUID(morg.id)
        fields = morg.to_orm_values(Destination.GIT_SYNC).direct

        # 1. Try by ID first (handles renames)
        if org_id in cache["org_ids"]:
            return [Upsert(
                model=Organization,
                id=org_id,
                values={"name": fields["name"], "is_active": fields["is_active"]},
                match_on="id",
            )]

        # 2. Try by name (cross-env ID sync)
        existing_by_name = cache["org_by_name"].get(morg.name)
        if existing_by_name is not None:
            return [Upsert(
                model=Organization,
                id=org_id,
                values={"id": org_id, "name": fields["name"], "is_active": fields["is_active"]},
                match_on="name",
            )]

        # 3. Insert new
        return [Upsert(
            model=Organization,
            id=org_id,
            values={"name": fields["name"], "is_active": fields["is_active"], "created_by": "git-sync"},
            match_on="id",
        )]

    def _resolve_role(self, mrole, cache: dict) -> "list[SyncOp]":
        """Resolve a role from manifest into SyncOps.

        ID-first, name-fallback upsert strategy using prefetch cache.
        Returns ops list without executing.
        """
        from uuid import UUID

        from bifrost.manifest_codec import Destination

        from src.models.orm.users import Role
        from src.services.sync_ops import SyncOp, Upsert  # noqa: F401

        role_id = UUID(mrole.id)
        fields = mrole.to_orm_values(Destination.GIT_SYNC).direct

        # 1. Try by ID first (handles renames)
        if role_id in cache["role_ids"]:
            return [Upsert(
                model=Role,
                id=role_id,
                values={"name": fields["name"]},
                match_on="id",
            )]

        # 2. Try by name (cross-env ID sync)
        existing_by_name = cache["role_by_name"].get(mrole.name)
        if existing_by_name is not None:
            return [Upsert(
                model=Role,
                id=role_id,
                values={"id": role_id, "name": fields["name"]},
                match_on="name",
            )]

        # 3. Insert new
        return [Upsert(
            model=Role,
            id=role_id,
            values={"name": fields["name"], "created_by": "git-sync"},
            match_on="id",
        )]

    async def _sync_role_assignments(self, entity_id, manifest_roles: list[str], junction_model, entity_fk_name: str) -> None:
        """Sync role assignments for an entity: add first, then remove (no permission gap).

        Args:
            entity_id: The entity's UUID
            manifest_roles: List of role UUID strings from manifest
            junction_model: The ORM model for the junction table (e.g. WorkflowRole)
            entity_fk_name: The FK column name on the junction table (e.g. 'workflow_id')
        """
        from uuid import UUID

        from sqlalchemy import delete as sa_delete
        from sqlalchemy.dialects.postgresql import insert

        desired_role_ids = {UUID(r) for r in manifest_roles}

        # Get current assignments
        entity_fk_col = getattr(junction_model, entity_fk_name)
        role_id_col = getattr(junction_model, "role_id")
        result = await self.db.execute(
            select(role_id_col).where(entity_fk_col == entity_id)
        )
        current_role_ids = {row[0] for row in result.all()}

        # ADD new assignments first (no permission gap)
        for role_id in desired_role_ids - current_role_ids:
            stmt = insert(junction_model).values(**{
                entity_fk_name: entity_id,
                "role_id": role_id,
                "assigned_by": "git-sync",
            }).on_conflict_do_nothing()
            await self.db.execute(stmt)

        # THEN remove stale assignments
        for role_id in current_role_ids - desired_role_ids:
            await self.db.execute(
                sa_delete(junction_model).where(
                    entity_fk_col == entity_id,
                    role_id_col == role_id,
                )
            )

    def _resolve_workflow(self, manifest_name: str, mwf, cache: dict) -> "list[SyncOp]":
        """Resolve a workflow from manifest into SyncOps.

        Uses prefetch cache for natural-key (path+function_name) or ID lookup.
        Returns ops list without executing.
        """
        from uuid import UUID

        from bifrost.manifest_codec import Destination

        from shared.identities import identity_label, run_identity_allowed
        from src.models.orm.workflow_roles import WorkflowRole
        from src.models.orm.workflows import Workflow
        from src.services.sync_ops import SyncOp, SyncRoles, Upsert  # noqa: F401

        wf_id = UUID(mwf.id)

        # Check prefetch cache for existing workflow
        existing_by_natural = cache["wf_by_natural"].get((mwf.path, mwf.function_name))

        # Source column values from the model; fix up organization_id to UUID and
        # name to the manifest key (resolver logic: the dict key is the canonical name).
        direct = mwf.to_orm_values(Destination.GIT_SYNC).direct
        wf_values = {
            **direct,
            "name": manifest_name,
            "organization_id": UUID(direct["organization_id"]) if direct.get("organization_id") else None,
        }

        target_id = existing_by_natural if existing_by_natural is not None else wf_id
        identity = cache["wf_run_identity"].get(target_id)
        if identity is not None and not run_identity_allowed(
            workflow_organization_id=wf_values["organization_id"], identity=identity
        ):
            raise ValueError(
                f"Workflow {mwf.path}::{mwf.function_name} runs unattended as "
                f"{identity_label(identity, cache['org_name_by_id'].get(identity.organization_id))} "
                f"(run_identity_id), which can't run workflows of organization "
                f"{wf_values['organization_id'] or 'Global'}; change its run_identity_id first"
            )

        ops: list[SyncOp] = []

        if existing_by_natural is not None:
            # Match on natural key — update (including ID if it changed)
            ops.append(Upsert(
                model=Workflow,
                id=existing_by_natural,
                values={"id": wf_id, **wf_values},
                match_on="id",
            ))
        else:
            # Same ID with a path/function rename, or a brand-new workflow —
            # both upsert by id with the same values.
            ops.append(Upsert(
                model=Workflow,
                id=wf_id,
                values=wf_values,
                match_on="id",
            ))

        # Role sync op. Fire whenever the entry carries a `roles` key — INCLUDING an
        # empty list — so emptying roles clears the bindings, matching install deploy
        # (full role sync). git-sync always serializes `roles` (model default []), so
        # a present-empty list reliably means "no roles" (B3). `is not None` guards a
        # hypothetical roles-less model; SyncRoles({}) deletes all rows.
        if not self._skip_role_sync and getattr(mwf, "roles", None) is not None:
            role_ids = {UUID(r) for r in mwf.roles}
            ops.append(SyncRoles(
                junction_model=WorkflowRole,
                entity_fk="workflow_id",
                entity_id=wf_id,
                role_ids=role_ids,
            ))

        return ops

    async def _resolve_workflow_ref(self, ref: str) -> "UUID | None":
        """Resolve a workflow reference: try UUID, then path::function_name, then name.

        Used by event subscription sync to support flexible workflow_id formats
        in the manifest (UUID, path::func, or workflow name).

        Returns UUID if found, None otherwise.
        """
        from uuid import UUID

        from src.models.orm.workflows import Workflow

        # 1. Try as UUID — direct ID match
        try:
            wf_id = UUID(ref)
            result = await self.db.execute(select(Workflow.id).where(Workflow.id == wf_id))
            if result.scalar_one_or_none():
                return wf_id
        except ValueError:
            # Not a UUID — fall through to path::func / name resolution
            logger.debug(f"workflow ref {ref!r} is not a UUID, trying alternate resolutions")

        # 2. Try as path::function_name
        if "::" in ref:
            path, func = ref.rsplit("::", 1)
            result = await self.db.execute(
                select(Workflow.id).where(Workflow.path == path, Workflow.function_name == func)
            )
            wf_id = result.scalar_one_or_none()
            if wf_id:
                return wf_id

        # 3. Try as workflow name
        result = await self.db.execute(select(Workflow.id).where(Workflow.name == ref))
        wf_id = result.scalar_one_or_none()
        if wf_id:
            return wf_id

        return None

    async def _resolve_portable_ref(self, ref: str) -> str | None:
        """Resolve a path::function_name portable ref to a workflow UUID string.

        Args:
            ref: A string like "workflows/foo.py::bar"

        Returns:
            UUID string if found, None otherwise
        """
        from src.models.orm.workflows import Workflow

        if "::" not in ref:
            return None

        path, _, function_name = ref.rpartition("::")
        if not path or not function_name:
            return None

        result = await self.db.execute(
            select(Workflow.id).where(
                Workflow.path == path,
                Workflow.function_name == function_name,
                Workflow.is_active.is_(True),
            )
        )
        wf_id = result.scalar_one_or_none()
        return str(wf_id) if wf_id else None

    async def _resolve_ref_field(self, data: dict, field_name: str) -> None:
        """Resolve a portable ref in a dict field to a UUID in-place.

        If the field value contains '::', attempts to resolve it.
        If resolution fails, the value is left unchanged (will be stored as-is).
        """
        value = data.get(field_name)
        if isinstance(value, str) and "::" in value:
            resolved = await self._resolve_portable_ref(value)
            if resolved:
                data[field_name] = resolved
                logger.info(f"Resolved portable ref '{value}' -> '{resolved}'")
            else:
                logger.warning(f"Could not resolve portable ref '{value}' for field '{field_name}'")
        elif isinstance(value, list):
            # Handle list fields like tool_ids
            resolved_list = []
            for item in value:
                if isinstance(item, str) and "::" in item:
                    resolved = await self._resolve_portable_ref(item)
                    resolved_list.append(resolved if resolved else item)
                else:
                    resolved_list.append(item)
            data[field_name] = resolved_list

    async def _resolve_deletions(
        self,
        work_dir: Path | None = None,
        manifest: "Manifest | None" = None,
        repo: "RepoStorage | None" = None,
        dry_run: bool = False,
        approved_deletes: set[tuple[str, str]] | None = None,
        lock_rows: bool = False,
    ) -> list:
        """Compute delete/deactivate ops for entities removed from the manifest.

        Optimized: pushes filtering to SQL with NOT IN clauses, returning only
        stale entity IDs. Executes bulk deletes inline instead of generating
        individual Delete/Deactivate ops.

        Deletion strategy per entity type:
        - Workflows, Forms, Agents, Apps: hard-delete (existing behavior)
        - Integrations, Configs, Events: hard-delete (manifest is source of truth)
        - Tables: soft-delete (keep data, set inactive — never created here currently)
        - Knowledge: not managed by git-sync (ephemeral, derived from documents)
        - Organizations, Roles: soft-delete (only git-sync created ones)

        Returns list of EntityChange entries for removed entities.
        """
        from uuid import UUID

        from sqlalchemy import delete as sa_delete
        from sqlalchemy import update as sa_update

        from src.models.contracts.github import EntityChange
        from src.models.orm.agents import Agent
        from src.models.orm.applications import Application
        from src.models.orm.config import Config
        from src.models.orm.events import EventSource, EventSubscription
        from src.models.orm.external_mcp import (
            MCPConnection,
            MCPConnectionTool,
            MCPServer,
            UserMCPCredential,
        )
        from src.models.orm.forms import Form
        from src.models.orm.integrations import Integration
        from src.models.orm.organizations import Organization
        from src.models.orm.tables import Table
        from src.models.orm.users import Role
        from src.models.orm.workflows import Workflow
        from src.services.manifest_generator import export_criteria

        if manifest is None:
            if work_dir:
                manifest = read_manifest_from_dir(work_dir / ".bifrost")
            else:
                raise ValueError("Either manifest or work_dir must be provided")

        _validate_manifest_paths_or_raise(manifest)

        # Build existence-check helpers based on repo or work_dir
        if repo:
            all_s3_paths = set(await repo.list(""))

            def _path_exists(p: str) -> bool:
                return p in all_s3_paths

            def _dir_exists(p: str) -> bool:
                prefix = p.rstrip("/") + "/"
                return any(sp.startswith(prefix) for sp in all_s3_paths)
        elif work_dir:
            def _path_exists(p: str) -> bool:
                return _confined_worktree_entry(work_dir, p) is not None

            def _dir_exists(p: str) -> bool:
                resolved = _confined_worktree_entry(work_dir, p)
                return resolved is not None and resolved.is_dir()
        else:
            def _path_exists(p: str) -> bool:
                return True

            def _dir_exists(p: str) -> bool:
                return True

        # Collect UUIDs of entities present in the manifest AND whose files exist.
        # Forms/agents now carry inline content under their UUID — there is no
        # required companion file. If ``path`` is set (back-compat), still gate
        # on file existence; otherwise the manifest entry alone is sufficient.
        present_wf_uuids = [
            UUID(mwf.id) for mwf in manifest.workflows.values()
            if _path_exists(mwf.path)
        ]
        present_form_uuids = [
            UUID(mform.id) for mform in manifest.forms.values()
            if not mform.path or _path_exists(mform.path)
        ]
        present_agent_uuids = [
            UUID(magent.id) for magent in manifest.agents.values()
            if not magent.path or _path_exists(magent.path)
        ]
        present_app_uuids = [
            UUID(mapp.id) for mapp in manifest.apps.values()
            if _dir_exists(mapp.path)
        ]

        present_integ_uuids = [UUID(m.id) for m in manifest.integrations.values()]
        present_config_uuids = [UUID(m.id) for m in manifest.configs.values()]
        present_claim_uuids = [UUID(m.id) for m in manifest.claims.values()]
        present_policy_rule_uuids = [UUID(m.id) for m in manifest.policy_rules.values()]
        present_table_uuids = [UUID(m.id) for m in manifest.tables.values()]
        present_file_policy_uuids = [
            UUID(m.id) for m in manifest.file_policies.values()
        ]
        present_event_uuids = [UUID(m.id) for m in manifest.events.values()]
        present_sub_uuids: list[UUID] = []
        for mes in manifest.events.values():
            for msub in mes.subscriptions:
                present_sub_uuids.append(UUID(msub.id))
        present_org_uuids = [UUID(m.id) for m in manifest.organizations]
        present_role_uuids = [UUID(m.id) for m in manifest.roles]

        # MCP servers and their nested connections + tools
        present_mcp_server_uuids: list[UUID] = [
            UUID(s.id) for s in manifest.mcp_servers.values()
        ]
        present_mcp_connection_uuids: list[UUID] = []
        for s in manifest.mcp_servers.values():
            for cid in s.connections.keys():
                present_mcp_connection_uuids.append(UUID(cid))

        entity_changes: list[EntityChange] = []
        now = datetime.now(timezone.utc)

        # Solution-managed rows (solution_id IS NOT NULL) have exactly one
        # writer: the deploy / git-connected-pull path. They are intentionally
        # excluded from the committed _repo/ manifest (manifest_generator skips
        # them), so they never appear in present_*_uuids — without this guard the
        # stale-entity sweep would match them all and hard-delete them via Core,
        # bypassing the before_flush backstop and wiping every installed
        # solution's entities on the next _repo/ git-sync. Exclude them centrally
        # so no per-entity caller can forget. (See platform-impact audit H1.)
        def _spare_solution_managed(model: type, q):
            if "solution_id" in model.__table__.columns:  # type: ignore[attr-defined]
                return q.where(model.solution_id.is_(None))  # type: ignore[attr-defined]
            return q

        # Helper: query stale IDs (+ names when available) and bulk-delete
        async def _bulk_delete(model: type, base_filter: list, present: list[UUID], entity_type: str) -> int:
            """Find IDs not in present list and delete them. Returns count."""
            from shared.role_membership import direct_role_inclusion_edges, lock_role_graph

            if model is Role and not dry_run:
                await lock_role_graph(self.db)
            has_name = "name" in model.__table__.columns  # type: ignore[attr-defined]
            if has_name:
                q = select(model.id, model.name).where(*base_filter)  # type: ignore[attr-defined]
            else:
                q = select(model.id).where(*base_filter)  # type: ignore[attr-defined]
            q = _spare_solution_managed(model, q)
            if present:
                q = q.where(model.id.notin_(present))  # type: ignore[attr-defined]
            if lock_rows:
                q = q.with_for_update()
            result = await self.db.execute(q)
            rows = result.all()
            if approved_deletes is not None:
                rows = [row for row in rows if (entity_type, str(row[0])) in approved_deletes]
            if not rows:
                return 0
            if model is Role:
                stale_roles = {row[0]: row[1] for row in rows}
                edges = await direct_role_inclusion_edges(self.db, stale_roles)
                linked_roles = {role_id for edge in edges for role_id in edge} & stale_roles.keys()
                if linked_roles:
                    raise DefinitionValidationError([
                        DefinitionIssue(
                            path=".bifrost/roles.yaml",
                            location=(),
                            code="role_has_inclusions",
                            message=(
                                f"{name} is still linked to other roles. Role inclusions are not stored "
                                "in .bifrost/, so remove them on the instance first (the role's Members "
                                "tab, or `bifrost roles exclude <role> <included-role>`), then sync again."
                            ),
                        )
                        for name in sorted(stale_roles[role_id] for role_id in linked_roles)
                    ])
            stale_ids = []
            for row in rows:
                sid = row[0]
                name = row[1] if has_name else str(sid)
                stale_ids.append(sid)
                logger.info(f"Deleting {model.__tablename__} {sid} ({name}) — removed from repo")  # type: ignore[attr-defined]
                entity_changes.append(EntityChange(
                    action="removed",
                    entity_type=entity_type,
                    name=name,
                    entity_id=str(sid),
                ))
            if not dry_run:
                await self.db.execute(
                    sa_delete(model).where(model.id.in_(stale_ids))  # type: ignore[attr-defined]
                )
            return len(stale_ids)

        # Helper: query stale IDs and soft-delete (deactivate)
        async def _bulk_deactivate(model: type, base_filter: list, present: list[UUID], entity_type: str) -> int:
            has_name = "name" in model.__table__.columns  # type: ignore[attr-defined]
            if has_name:
                q = select(model.id, model.name).where(*base_filter)  # type: ignore[attr-defined]
            else:
                q = select(model.id).where(*base_filter)  # type: ignore[attr-defined]
            q = _spare_solution_managed(model, q)
            if present:
                q = q.where(model.id.notin_(present))  # type: ignore[attr-defined]
            if lock_rows:
                q = q.with_for_update()
            result = await self.db.execute(q)
            rows = result.all()
            if approved_deletes is not None:
                rows = [row for row in rows if (entity_type, str(row[0])) in approved_deletes]
            if not rows:
                return 0
            stale_ids = []
            for row in rows:
                sid = row[0]
                name = row[1] if has_name else str(sid)
                stale_ids.append(sid)
                logger.info(f"Deactivating {model.__tablename__} {sid} ({name}) — removed from manifest")  # type: ignore[attr-defined]
                entity_changes.append(EntityChange(
                    action="removed",
                    entity_type=entity_type,
                    name=name,
                    entity_id=str(sid),
                ))
            if not dry_run:
                await self.db.execute(
                    sa_update(model)
                    .where(model.id.in_(stale_ids))  # type: ignore[attr-defined]
                    .values(is_active=False, updated_at=now)
                )
            return len(stale_ids)

        # Every sweep below is limited to the rows the manifest export would
        # have written (export_criteria), so a row the export leaves out is
        # never mistaken for one removed from the repo.

        # Delete subscriptions before workflows. Workflow deletion cascades to
        # subscriptions; preview and dry-run revalidation must see the same
        # explicit deletion set as the real apply phase. Subscriptions are
        # exported only under an exported source.
        exported_sources = select(EventSource.id).where(
            *export_criteria(EventSource), EventSource.solution_id.is_(None)
        )
        await _bulk_delete(
            EventSubscription,
            [
                *export_criteria(EventSubscription),
                EventSubscription.event_source_id.in_(exported_sources),
            ],
            present_sub_uuids,
            "event_subscriptions",
        )

        # Delete workflows synced from git that are no longer present
        await _bulk_delete(
            Workflow,
            [*export_criteria(Workflow), Workflow.path.isnot(None)],
            present_wf_uuids,
            "workflows",
        )

        # Delete integrations not in manifest
        await _bulk_delete(
            Integration,
            export_criteria(Integration),
            present_integ_uuids,
            "integrations",
        )

        # Delete configs not in manifest (skip integration-schema-linked configs —
        # those are user-set values managed by IntegrationConfigSchema cascade).
        # The workspace manifest omits configs attached to non-exportable
        # Integrations, so those rows cannot represent a user deletion from Git.
        exported_integration_ids = select(Integration.id).where(
            *export_criteria(Integration)
        )
        cfg_q = select(
            Config.id, Config.organization_id, Config.key, Config.integration_id
        ).where(
            Config.config_schema_id.is_(None),
            or_(
                Config.integration_id.is_(None),
                Config.integration_id.in_(exported_integration_ids),
            ),
        )
        if present_config_uuids:
            cfg_q = cfg_q.where(Config.id.notin_(present_config_uuids))
        if lock_rows:
            cfg_q = cfg_q.with_for_update()
        cfg_result = await self.db.execute(cfg_q)
        stale_cfg_rows = cfg_result.all()
        if approved_deletes is not None:
            stale_cfg_rows = [
                row for row in stale_cfg_rows
                if ("configs", str(row[0])) in approved_deletes
            ]
        stale_cfg_ids = [row[0] for row in stale_cfg_rows]
        if stale_cfg_ids:
            for sid, s_org_id, s_key, integration_id in stale_cfg_rows:
                logger.info(f"Deleting config {sid} — removed from repo")
                entity_changes.append(EntityChange(
                    action="removed",
                    entity_type="configs",
                    name=str(sid),
                    entity_id=str(sid),
                ))
                if not dry_run and integration_id is None:
                    self.config_scopes_touched.add(
                        str(s_org_id) if s_org_id is not None else None
                    )
            if not dry_run:
                await self.db.execute(
                    sa_delete(Config).where(Config.id.in_(stale_cfg_ids))
                )

        # Tables not in manifest (data preserved — report as "keep")
        table_q = select(Table.id, Table.name)
        if present_table_uuids:
            table_q = table_q.where(Table.id.notin_(present_table_uuids))
        table_result = await self.db.execute(table_q)
        for row in table_result.all():
            logger.info(f"Table {row[0]} ({row[1]}) not in manifest (data preserved)")
            entity_changes.append(EntityChange(
                action="keep",
                entity_type="tables",
                name=row[1] or str(row[0]),
                entity_id=str(row[0]),
            ))

        # Delete file policies not in manifest.
        FilePolicy = _load_file_policy_model()
        await _bulk_delete(
            FilePolicy,
            [],
            present_file_policy_uuids,
            "file_policies",
        )

        # Delete custom claims not in manifest.
        from src.models.orm.custom_claims import CustomClaim

        await _bulk_delete(CustomClaim, [], present_claim_uuids, "claims")

        # Delete non-builtin policy rules not in manifest.
        from src.models.orm.policy_rule import PolicyRule as PolicyRuleOrm

        await _bulk_delete(
            PolicyRuleOrm,
            export_criteria(PolicyRuleOrm),
            present_policy_rule_uuids,
            "policy_rules",
        )

        # Delete event sources not in manifest
        await _bulk_delete(
            EventSource, export_criteria(EventSource), present_event_uuids, "events"
        )

        # Delete forms not in manifest
        await _bulk_delete(
            Form,
            export_criteria(Form),
            present_form_uuids,
            "forms",
        )

        # Delete agents not in manifest
        await _bulk_delete(Agent, export_criteria(Agent), present_agent_uuids, "agents")

        # Delete apps not in manifest
        await _bulk_delete(
            Application, export_criteria(Application), present_app_uuids, "applications"
        )

        # External MCP cleanup. Delete leaves first, then connections, then
        # servers — although CASCADE FKs on the schema make later deletes
        # idempotent if leaves already vanished.

        # Tool catalog: delete any (connection_id, tool_name) row whose
        # connection is in-manifest but whose tool_name is not present in
        # the manifest's tool list for that connection. Tools for orphaned
        # connections are reaped by the connection delete below via CASCADE.
        if present_mcp_connection_uuids:
            present_tool_keys: set[tuple[UUID, str]] = set()
            for mserver in manifest.mcp_servers.values():
                for cid, mconn in mserver.connections.items():
                    cid_uuid = UUID(cid)
                    for mtool in mconn.tools:
                        present_tool_keys.add((cid_uuid, mtool.tool_name))

            tool_q = select(MCPConnectionTool.id, MCPConnectionTool.tool_name, MCPConnectionTool.connection_id).where(
                MCPConnectionTool.connection_id.in_(present_mcp_connection_uuids)
            )
            if lock_rows:
                tool_q = tool_q.with_for_update()
            tool_rows = (await self.db.execute(tool_q)).all()
            stale_tool_ids: list[UUID] = []
            for row in tool_rows:
                if (row[2], row[1]) not in present_tool_keys:
                    if approved_deletes is not None and (
                        "mcp_connection_tools", str(row[0])
                    ) not in approved_deletes:
                        continue
                    stale_tool_ids.append(row[0])
                    logger.info(
                        f"Deleting mcp_connection_tools {row[0]} ({row[1]}) — removed from manifest"
                    )
                    entity_changes.append(EntityChange(
                        action="removed",
                        entity_type="mcp_connection_tools",
                        name=row[1] or str(row[0]),
                        entity_id=str(row[0]),
                    ))
            if stale_tool_ids and not dry_run:
                await self.db.execute(
                    sa_delete(MCPConnectionTool).where(
                        MCPConnectionTool.id.in_(stale_tool_ids)
                    )
                )

        # Delete connections not in manifest (cascades to tools + user creds)
        await _bulk_delete(
            MCPConnection,
            [],
            present_mcp_connection_uuids,
            "mcp_connections",
        )
        # Delete servers not in manifest (cascades to connections, tools, creds)
        await _bulk_delete(
            MCPServer,
            [],
            present_mcp_server_uuids,
            "mcp_servers",
        )
        # ``user_mcp_credentials`` rows are user-owned, not manifest-owned —
        # they're created via the per-user OAuth connect flow. CASCADE on
        # connection_id handles cleanup when a connection is removed above;
        # we never bulk-delete by manifest absence. Reference the model so
        # the import isn't flagged as unused.
        _ = UserMCPCredential

        # Soft-delete organizations not in manifest (only when manifest has
        # orgs). The provider organization is never deactivated, here or
        # through the API.
        if present_org_uuids:
            await _bulk_deactivate(
                Organization,
                [Organization.is_active == True, Organization.is_provider.is_(False)],  # noqa: E712
                present_org_uuids,
                "organizations",
            )

        # Delete roles not in manifest (only when manifest has roles).
        # Builtin roles (Platform Admin, User, Platform Operator) are never
        # portable manifest content — they're never in `manifest.roles` —
        # but they're real, FK-referenced-by-users rows. Never sweep them
        # as "removed from repo".
        if present_role_uuids:
            from shared.builtin_roles import BUILTIN_ROLE_IDS

            await _bulk_delete(
                Role, [], present_role_uuids + list(BUILTIN_ROLE_IDS), "roles"
            )

        return entity_changes

    async def _resolve_integration(self, integ_name: str, minteg, cache: dict | None = None) -> "list[SyncOp]":
        """Resolve an integration from manifest into SyncOps.

        Upserts the integration and directly executes config schema, oauth
        provider, and mapping sub-operations (these are complex sub-object
        syncs without their own resolution pattern).
        Uses prefetch cache for lookups when available.
        """
        from uuid import UUID

        from sqlalchemy.dialects.postgresql import insert

        from src.models.orm.integrations import Integration, IntegrationConfigSchema, IntegrationMapping
        from src.models.orm.oauth import OAuthProvider
        from src.services.sync_ops import SyncOp, Upsert  # noqa: F401

        from bifrost.manifest_codec import Destination

        integ_id = UUID(minteg.id)
        fields = minteg.to_orm_values(Destination.GIT_SYNC).direct

        parent_integration_id = (
            UUID(minteg.parent_integration_id)
            if minteg.parent_integration_id else None
        )
        is_root = parent_integration_id is None

        # Roots resolve by public name. Child names are intentionally opaque;
        # their portability identity is the root definition plus instance key.
        if cache is not None:
            existing_by_name = (
                cache["integ_by_name"].get(integ_name)
                if is_root
                else cache["integ_by_parent_key"].get(
                    (parent_integration_id, minteg.instance_key)
                )
            )
        else:
            lookup = [Integration.is_deleted.is_(False)]
            if is_root:
                lookup.extend([
                    Integration.parent_integration_id.is_(None),
                    Integration.name == integ_name,
                ])
            else:
                lookup.extend([
                    Integration.parent_integration_id == parent_integration_id,
                    Integration.instance_key == minteg.instance_key,
                ])
            by_name = await self.db.execute(select(Integration.id).where(*lookup))
            existing_by_name = by_name.scalar_one_or_none()

        # Manifests created before connection instances did not carry an
        # authentication_method. Preserve their established OAuth shape rather
        # than silently converting an OAuth definition into config auth.
        authentication_method = minteg.authentication_method
        if "authentication_method" not in minteg.model_fields_set:
            authentication_method = "oauth" if minteg.oauth_provider else "config"

        integ_values: dict = {
            "name": (
                integ_name
                if is_root
                else f"{parent_integration_id}::{minteg.instance_key}"
            ),
            "parent_integration_id": parent_integration_id,
            "instance_key": minteg.instance_key,
            "instance_name": minteg.instance_name or integ_name,
            "authentication_method": authentication_method,
            "description": fields.get("description"),
            "notes": fields.get("notes"),
            "workflow_links": fields["workflow_links"],
            "entity_id": fields["entity_id"],
            "connection_fields": fields["connection_fields"],
            "allow_personal_connections": fields["allow_personal_connections"],
            "entity_id_name": fields["entity_id_name"],
            "default_entity_id": fields["default_entity_id"],
            "list_entities_data_provider_id": (
                UUID(fields["list_entities_data_provider_id"])
                if fields["list_entities_data_provider_id"] else None
            ),
            "is_deleted": False,
        }

        # Upsert integration row FIRST (must exist before config schema / mapping FKs)
        id_was_rewritten = existing_by_name is not None and existing_by_name != integ_id
        if existing_by_name is not None:
            # The database-only child name is generated on creation. Do not
            # replace it with a manifest value during a portable upsert.
            if not is_root:
                integ_values.pop("name")
            upsert_op = Upsert(
                model=Integration,
                id=existing_by_name,
                values={"id": integ_id, **integ_values},
                match_on="id",
            )
        else:
            upsert_op = Upsert(
                model=Integration,
                id=integ_id,
                values=integ_values,
                match_on="id",
            )
        await upsert_op.execute(self.db)

        # If the upsert rewrote the integration's PK (cross-env id sync), the
        # FK ON UPDATE CASCADE on integration_config_schema, integration_mappings,
        # and configs migrated those rows from existing_by_name → integ_id in the
        # same statement. The prefetch cache is still keyed on the OLD id, so
        # refresh dependent caches before we read them — otherwise the
        # upsert-by-natural-key path below misses the (now-migrated) rows and
        # tries to INSERT, hitting unique-index violations.
        if id_was_rewritten and cache is not None:
            cs_refresh = await self.db.execute(
                select(IntegrationConfigSchema).where(
                    IntegrationConfigSchema.integration_id == integ_id
                )
            )
            cache["integ_cs"][integ_id] = {
                cs.key: cs for cs in cs_refresh.scalars().all()
            }
            cache["integ_cs"].pop(existing_by_name, None)

            m_refresh = await self.db.execute(
                select(IntegrationMapping).where(
                    IntegrationMapping.integration_id == integ_id
                )
            )
            cache["integ_mappings"][integ_id] = {
                str(m.organization_id) if m.organization_id else None: m
                for m in m_refresh.scalars().all()
            }
            cache["integ_mappings"].pop(existing_by_name, None)

            # _resolve_config runs later and reads cache["config_by_natural"]
            # keyed on (key, integ_id, org_id). After CASCADE the underlying
            # rows live under integ_id; rewrite cache keys to match so the
            # update path is taken instead of an insert that would collide.
            cfg_natural = cache.get("config_by_natural")
            if cfg_natural:
                stale_keys = [k for k in cfg_natural if k[1] == existing_by_name]
                for old_key in stale_keys:
                    cfg_natural[(old_key[0], integ_id, old_key[2])] = cfg_natural.pop(old_key)

            # A root ID rewrite cascades into child rows in Postgres. Rekey the
            # instance natural-key cache and every child's schema-owner map so
            # a following child import resolves the now-rekeyed root schema
            # instead of inserting a duplicate connection instance.
            cache["integ_ids"].discard(existing_by_name)
            cache["integ_ids"].add(integ_id)
            parent_key_cache = cache["integ_by_parent_key"]
            for old_key, old_value in list(parent_key_cache.items()):
                parent_id, instance_key = old_key
                new_key = (
                    integ_id if parent_id == existing_by_name else parent_id,
                    instance_key,
                )
                new_value = integ_id if old_value == existing_by_name else old_value
                if new_key != old_key or new_value != old_value:
                    parent_key_cache.pop(old_key)
                    parent_key_cache[new_key] = new_value

            definition_ids = cache["integ_definition_id"]
            if is_root:
                for child_id, definition_id in list(definition_ids.items()):
                    if definition_id == existing_by_name:
                        definition_ids[child_id] = integ_id
                definition_ids.pop(existing_by_name, None)
                definition_ids[integ_id] = integ_id
            else:
                definition_id = definition_ids.pop(
                    existing_by_name, parent_integration_id
                )
                definition_ids[integ_id] = definition_id

        if cache is not None:
            if is_root:
                cache["integ_by_name"][integ_name] = integ_id
                cache["integ_definition_id"][integ_id] = integ_id
            else:
                cache["integ_by_parent_key"][(
                    parent_integration_id, minteg.instance_key
                )] = integ_id
                cache["integ_definition_id"][integ_id] = parent_integration_id

        # Sync shared schema on roots only. Instances retain independent
        # Config/OAuth/mapping rows but must never clone schema rows.
        # Root schema upserts preserve IDs because Config rows reference them.
        from sqlalchemy import delete as sa_delete

        from src.repositories.integrations import retype_integration_config_values
        if not is_root:
            existing_cs_by_key = {}
        elif cache is not None:
            existing_cs_by_key = dict(cache["integ_cs"].get(integ_id, {}))
        else:
            existing_cs_result = await self.db.execute(
                select(IntegrationConfigSchema).where(
                    IntegrationConfigSchema.integration_id == integ_id
                )
            )
            existing_cs_by_key = {cs.key: cs for cs in existing_cs_result.scalars().all()}
        manifest_cs_keys = {cs.key for cs in minteg.config_schema} if is_root else set()

        for cs in minteg.config_schema if is_root else []:
            if cs.key in existing_cs_by_key:
                existing_cs = existing_cs_by_key[cs.key]
                retyped = existing_cs.type != cs.type
                existing_cs.type = cs.type
                if retyped:
                    await retype_integration_config_values(self.db, integ_id, cs.key, cs.type)
                existing_cs.required = cs.required
                existing_cs.description = cs.description
                existing_cs.options = cs.options
                existing_cs.option_labels = cs.option_labels
                existing_cs.position = cs.position
            else:
                cs_stmt = insert(IntegrationConfigSchema).values(
                    integration_id=integ_id,
                    key=cs.key,
                    type=cs.type,
                    required=cs.required,
                    description=cs.description,
                    options=cs.options,
                    option_labels=cs.option_labels,
                    position=cs.position,
                )
                await self.db.execute(cs_stmt)

        removed_keys = set(existing_cs_by_key.keys()) - manifest_cs_keys
        if removed_keys:
            await self.db.execute(
                sa_delete(IntegrationConfigSchema).where(
                    IntegrationConfigSchema.integration_id == integ_id,
                    IntegrationConfigSchema.key.in_(removed_keys),
                )
            )

        if cache is not None and is_root:
            cs_refresh = await self.db.execute(
                select(IntegrationConfigSchema).where(
                    IntegrationConfigSchema.integration_id == integ_id
                )
            )
            cache["integ_cs"][integ_id] = {
                cs.key: cs for cs in cs_refresh.scalars().all()
            }

        # Sync OAuth provider (structure only — client_secret never imported)
        if minteg.oauth_provider:
            op_data = minteg.oauth_provider
            op_stmt = insert(OAuthProvider).values(
                provider_name=op_data.provider_name,
                display_name=op_data.display_name,
                oauth_flow_type=op_data.oauth_flow_type,
                client_id=op_data.client_id,
                encrypted_client_secret=b"",  # placeholder — needs manual setup
                authorization_url=op_data.authorization_url,
                token_url=op_data.token_url,
                token_url_defaults=op_data.token_url_defaults or {},
                scopes=op_data.scopes or [],
                redirect_uri=op_data.redirect_uri,
                provider_metadata=(
                    {"tenant_id": op_data.tenant_id}
                    if op_data.tenant_id is not None else {}
                ),
                integration_id=integ_id,
            ).on_conflict_do_update(
                constraint="uq_oauth_providers_integration_id",
                set_={
                    "display_name": op_data.display_name,
                    "oauth_flow_type": op_data.oauth_flow_type,
                    **(
                        {"client_id": op_data.client_id}
                        if (
                            op_data.oauth_flow_type == "workload_identity"
                            or (
                                op_data.client_id
                                and op_data.client_id != "__NEEDS_SETUP__"
                            )
                        )
                        else {}
                    ),
                    "authorization_url": op_data.authorization_url,
                    "token_url": op_data.token_url,
                    "token_url_defaults": op_data.token_url_defaults or {},
                    "scopes": op_data.scopes or [],
                    "redirect_uri": op_data.redirect_uri,
                    **(
                        {
                            "provider_metadata": OAuthProvider.provider_metadata.op(
                                "||"
                            )({"tenant_id": op_data.tenant_id})
                        }
                        if op_data.tenant_id is not None
                        else {}
                    ),
                    "updated_at": datetime.now(timezone.utc),
                },
            )
            await self.db.execute(op_stmt)

        # Sync mappings: upsert by (integration_id, organization_id) to preserve oauth_token_id
        if cache is not None:
            existing_m_by_org: dict[str | None, IntegrationMapping] = dict(cache["integ_mappings"].get(integ_id, {}))
        else:
            existing_m_result = await self.db.execute(
                select(IntegrationMapping).where(
                    IntegrationMapping.integration_id == integ_id
                )
            )
            existing_m_by_org = {
                str(m.organization_id) if m.organization_id else None: m
                for m in existing_m_result.scalars().all()
            }
        manifest_org_ids = {mapping.organization_id for mapping in minteg.mappings}

        for mapping in minteg.mappings:
            org_key = mapping.organization_id  # str or None
            if org_key in existing_m_by_org:
                existing_m = existing_m_by_org[org_key]
                existing_m.entity_id = mapping.entity_id
                existing_m.entity_name = mapping.entity_name
                existing_m.connection_field_overrides = mapping.connection_field_overrides
                if mapping.oauth_token_id is not None:
                    existing_m.oauth_token_id = UUID(mapping.oauth_token_id)
            else:
                m_stmt = insert(IntegrationMapping).values(
                    integration_id=integ_id,
                    organization_id=UUID(mapping.organization_id) if mapping.organization_id else None,
                    entity_id=mapping.entity_id,
                    entity_name=mapping.entity_name,
                    connection_field_overrides=mapping.connection_field_overrides,
                    oauth_token_id=UUID(mapping.oauth_token_id) if mapping.oauth_token_id else None,
                )
                await self.db.execute(m_stmt)

        for org_key, existing_m in existing_m_by_org.items():
            if org_key not in manifest_org_ids:
                await self.db.execute(
                    sa_delete(IntegrationMapping).where(
                        IntegrationMapping.id == existing_m.id
                    )
                )

        # Return empty list — all operations executed directly above
        return []

    def _resolve_config(self, mcfg, cache: dict) -> "list[SyncOp]":
        """Resolve a config entry from manifest into SyncOps.

        Uses prefetch cache for lookup. Values and types are decided by
        ``src.services.config_values.stored_manifest_value``: a secret without
        a manifest value keeps the stored one; declaration metadata still
        updates.
        """
        from uuid import UUID

        from src.models.orm.config import Config
        from src.services.sync_ops import SyncOp, Upsert  # noqa: F401

        from bifrost.manifest_codec import Destination

        vals = mcfg.to_orm_values(Destination.GIT_SYNC).direct
        cfg_id = UUID(vals["id"])
        integ_id = UUID(vals["integration_id"]) if vals["integration_id"] else None
        org_id = UUID(vals["organization_id"]) if vals["organization_id"] else None

        # Track both scopes when a standalone config moves between them.
        if cfg_id in cache["standalone_config_scopes"]:
            self.config_scopes_touched.add(cache["standalone_config_scopes"][cfg_id])
        if integ_id is None:
            self.config_scopes_touched.add(str(org_id) if org_id is not None else None)

        # Check prefetch cache for existing config by natural key
        cache_hit = cache["config_by_natural"].get((vals["key"], integ_id, org_id))
        schema = None
        if integ_id is not None:
            definition_id = cache.get("integ_definition_id", {}).get(
                integ_id, integ_id
            )
            schema = cache.get("integ_cs", {}).get(definition_id, {}).get(
                vals["key"]
            )
        schema_id = schema.id if schema is not None else None

        from src.models.enums import ConfigType
        from src.services.config_values import (
            config_type_for_schema_type,
            stored_manifest_value,
        )

        # An integration value has its schema field's type; anything else
        # the type the manifest declares.
        ct = (
            config_type_for_schema_type(schema.type)
            if schema is not None
            else ConfigType(vals["config_type"])
            if isinstance(vals["config_type"], str)
            else vals["config_type"]
        )

        if cache_hit is not None:
            existing_id, existing_value, _config_schema_id, existing_type = cache_hit

            # Update existing row (including ID if it changed)
            update_values: dict = {
                "id": cfg_id,
                "key": vals["key"],
                "config_type": ct,
                "description": vals["description"],
                "required": vals["required"],
                "position": vals["position"],
                "integration_id": integ_id,
                "organization_id": org_id,
                "updated_by": "git-sync",
            }
            if schema_id is not None:
                update_values["config_schema_id"] = schema_id
            update_values["value"] = stored_manifest_value(
                vals["key"],
                config_type=ct,
                manifest_value=vals["value"],
                current=existing_value,
                current_type=existing_type,
            )

            return [Upsert(
                model=Config,
                id=existing_id,
                values=update_values,
                match_on="id",
            )]
        else:
            # New config — return Upsert op (uses ON CONFLICT)
            insert_values: dict = {
                "key": vals["key"],
                "config_type": ct,
                "description": vals["description"],
                "required": vals["required"],
                "position": vals["position"],
                "integration_id": integ_id,
                "organization_id": org_id,
                "value": stored_manifest_value(
                    vals["key"], config_type=ct, manifest_value=vals["value"]
                ),
                "updated_by": "git-sync",
            }
            if schema_id is not None:
                insert_values["config_schema_id"] = schema_id
            return [Upsert(
                model=Config,
                id=cfg_id,
                values=insert_values,
                match_on="id",
            )]

    def _resolve_policy_rule(self, mrule, cache: dict) -> "list[SyncOp]":
        """Resolve a named policy rule from manifest into SyncOps.

        Upserts by natural key (name, domain, organization_id) — non-destructive:
        updates existing rows and inserts new ones. Must run BEFORE
        _resolve_table and _resolve_file_policy so that $ref entries in those
        entities can resolve against already-committed rules.
        """
        from datetime import datetime, timezone
        from uuid import UUID

        from src.models.orm.policy_rule import PolicyRule as PolicyRuleOrm
        from src.services.sync_ops import SyncOp, Upsert  # noqa: F401

        from bifrost.manifest_codec import Destination

        vals = mrule.to_orm_values(Destination.GIT_SYNC).direct
        rule_id = UUID(vals["id"])
        org_id = UUID(vals["organization_id"]) if vals["organization_id"] else None
        now = datetime.now(timezone.utc)

        cache_hit = cache["policy_rule_by_natural"].get((vals["name"], vals["domain"], org_id))

        base_values: dict = {
            "id": rule_id,
            "name": vals["name"],
            "domain": vals["domain"],
            "description": vals["description"],
            "body": vals["body"],
            "organization_id": org_id,
        }

        if cache_hit is not None:
            existing_id = cache_hit
            return [Upsert(
                model=PolicyRuleOrm,
                id=existing_id,
                values=base_values,
                match_on="id",
            )]
        else:
            # PolicyRule.created_at/updated_at have Python-side defaults only (no
            # server_default), so Core INSERT must supply them explicitly.
            return [Upsert(
                model=PolicyRuleOrm,
                id=rule_id,
                values={**base_values, "created_at": now, "updated_at": now},
                match_on="id",
            )]

    def _resolve_app(self, mapp, cache: dict) -> "list[SyncOp]":
        """Resolve an app from manifest into SyncOps (metadata only).
        Uses prefetch cache for slug lookup.
        """
        from pathlib import PurePosixPath
        from uuid import UUID

        from src.models.orm.app_roles import AppRole
        from src.models.orm.applications import Application
        from src.services.sync_ops import SyncOp, SyncRoles, Upsert  # noqa: F401

        # repo_path is now the directory directly (no /app.yaml to strip)
        repo_path = mapp.path.rstrip("/") if mapp.path else None

        # Slug from manifest entry, or derive from repo_path leaf
        slug = mapp.slug or (PurePosixPath(repo_path).name if repo_path else None)
        if not slug:
            logger.warning(f"App {mapp.id} has no slug or path, skipping")
            return []

        if not repo_path:
            repo_path = f"apps/{slug}"

        app_id = UUID(mapp.id)
        org_id = UUID(mapp.organization_id) if mapp.organization_id else None

        # Check prefetch cache for existing app by slug
        existing_id = cache["app_by_slug"].get(slug)

        from bifrost.manifest_codec import Destination
        _direct = mapp.to_orm_values(Destination.GIT_SYNC).direct
        app_values = {
            **_direct,
            # resolver overrides: slug derived from path, repo_path defaulted,
            # organization_id already converted to UUID above.
            "slug": slug,
            "repo_path": repo_path,
            "organization_id": org_id,
        }

        ops: list[SyncOp] = []

        if existing_id is not None:
            ops.append(Upsert(
                model=Application,
                id=existing_id,
                values={"id": app_id, **app_values},
                match_on="id",
            ))
        else:
            ops.append(Upsert(
                model=Application,
                id=app_id,
                values=app_values,
                match_on="id",
            ))

        # Role sync op — fire on present-empty too, to clear bindings (B3; see _resolve_workflow).
        if not self._skip_role_sync and getattr(mapp, "roles", None) is not None:
            role_ids = {UUID(r) for r in mapp.roles}
            ops.append(SyncRoles(
                junction_model=AppRole,
                entity_fk="app_id",
                entity_id=app_id,
                role_ids=role_ids,
            ))

        return ops

    async def _resolve_table(self, table_name: str, mtable, cache: dict | None = None) -> "list[SyncOp]":
        """Resolve a table definition from manifest into SyncOps (schema only, no data).

        Uses prefetch cache for lookups when available.
        Two-pass natural-key lookup (mirrors _resolve_workflow):
        1. Match by (name, organization_id) — if found, update including ID realignment
        2. Match by ID — if found, update name/schema
        3. Otherwise insert new

        ID realignment ensures the DB row ID matches the manifest UUID so that
        _resolve_deletions can correctly identify which tables are present.
        Documents are preserved in all cases (cascade is on the table row, and
        we never delete the row here).
        """
        from uuid import UUID

        from sqlalchemy import update
        from sqlalchemy.dialects.postgresql import insert

        from bifrost.manifest import ManifestTable
        from bifrost.manifest_codec import Destination
        from shared.policies.probe import make_seed_admin_bypass
        from src.models.contracts.policies import TablePolicies
        from src.models.orm.tables import Table
        from src.services.sync_ops import SyncOp  # noqa: F401

        src = ManifestTable.model_validate(mtable).to_orm_values(Destination.GIT_SYNC).direct
        table_id = UUID(src["id"])
        org_id = UUID(src["organization_id"]) if src["organization_id"] else None
        now = datetime.now(timezone.utc)

        # Manifest-carried policies → Table.access JSONB. The manifest stores
        # policies as a flat list; wrap to ``{"policies": [...]}`` here to
        # match the JSONB shape expected by `_load_policies`. When the entry
        # has no policies (older bundles or hand-authored YAML that omits the
        # field), seed admin_bypass so platform admins aren't locked out —
        # same default the REST create path uses.
        #
        # SECURITY: ManifestPolicy.when is typed as `dict | None` (permissive),
        # so the manifest model alone does NOT validate the AST. Re-validate
        # through TablePolicies before persisting, mirroring the REST create /
        # update path. ValidationError propagates to the import caller so a
        # malformed tables.yaml fails loudly rather than landing an
        # unparseable AST in the DB. Pattern: fail loud at the writer, fail
        # closed at the reader (load_resolved_table_policies in table_policy_loader.py).
        policies = src["policies"]
        if policies is not None:
            policies_list = [p.model_dump(mode="json", by_alias=True) for p in policies]
            access = {"policies": policies_list}
            # Validate AST shape — raises ValidationError on a malformed when-clause.
            policy_model = TablePolicies(**access)
            # ORDERING NOTE (Task 10): _resolve_policy_rule will run BEFORE this
            # validation in the import ordering, so manifest-shipped rules will
            # already exist in the DB by the time we reach this check. Until Task 10
            # lands, only pre-existing rules (built-ins or already imported) resolve.
            #
            # Fail closed: resolve $ref entries against real rules. Validate on a
            # deep copy so the WRITTEN `access` dict retains {"$ref": "name"} form
            # (resolve_policy_refs mutates in-place).
            from shared.policy_rules import (
                PolicyRuleDomainMismatch,
                PolicyRuleNotFound,
                resolve_policy_refs,
            )
            from src.repositories.policy_rule import PolicyRuleRepository

            ref_repo = PolicyRuleRepository(
                self.db, org_id=org_id, is_superuser=True
            )
            try:
                await resolve_policy_refs(
                    policy_model.model_copy(deep=True),
                    repo=ref_repo,
                    action_domain="table",
                )
            except (PolicyRuleNotFound, PolicyRuleDomainMismatch) as exc:
                raise ValueError(
                    f"table {table_name!r} policy ref unresolvable: {exc}"
                ) from exc
        else:
            access = make_seed_admin_bypass()

        # 1. Look up by natural key (name + org) — use cache if available
        if cache is not None:
            existing_by_natural = cache["table_by_natural"].get((table_name, org_id))
        else:
            natural_q = select(Table.id).where(
                Table.name == table_name,
                Table.organization_id == org_id,
            )
            existing_by_natural = (await self.db.execute(natural_q)).scalar_one_or_none()

        if existing_by_natural is not None:
            previous_access = (await self.db.execute(
                select(Table.access).where(Table.id == existing_by_natural)
            )).scalar_one()
            if previous_access != access or existing_by_natural != table_id:
                self.table_policy_changes.add(str(existing_by_natural))
            if existing_by_natural != table_id:
                # ID mismatch (cross-env) — realign the DB row's ID to the manifest ID.
                # Documents have ON UPDATE CASCADE on table_id so they follow along.
                logger.info(
                    f"Realigning table {table_name!r}: DB id={existing_by_natural} → manifest id={table_id}"
                )
            await self.db.execute(
                update(Table)
                .where(Table.id == existing_by_natural)
                .values(
                    id=table_id,
                    description=src["description"],
                    schema=src["schema"],
                    access=access,
                    updated_at=now,
                )
            )
            return []

        # 2. Look up by ID (name changed, same ID) — use cache if available
        if cache is not None:
            existing_by_id = table_id if table_id in cache["table_ids"] else None
        else:
            existing_by_id = (
                await self.db.execute(select(Table.id).where(Table.id == table_id))
            ).scalar_one_or_none()

        if existing_by_id is not None:
            previous_access = (await self.db.execute(
                select(Table.access).where(Table.id == table_id)
            )).scalar_one()
            if previous_access != access:
                self.table_policy_changes.add(str(table_id))
            await self.db.execute(
                update(Table)
                .where(Table.id == table_id)
                .values(
                    name=table_name,
                    description=src["description"],
                    schema=src["schema"],
                    access=access,
                    updated_at=now,
                )
            )
            return []

        # 3. New table — insert
        stmt = insert(Table).values(
            id=table_id,
            name=table_name,
            description=src["description"],
            organization_id=org_id,
            schema=src["schema"],
            access=access,
            created_by="git-sync",
        ).on_conflict_do_nothing()
        await self.db.execute(stmt)

        return []

    async def _resolve_file_policy(self, mpolicy, cache: dict | None = None) -> "list[SyncOp]":
        """Resolve a file policy definition from manifest into the DB.

        Uses upsert-by-natural-key ``(organization_id, location, path)`` so
        global and org-scoped policy rows round-trip without duplicating when
        IDs differ across environments.
        """
        from uuid import UUID

        from sqlalchemy import update
        from sqlalchemy.dialects.postgresql import insert

        from bifrost.manifest import ManifestFilePolicy
        from bifrost.manifest_codec import Destination
        from src.services.sync_ops import SyncOp  # noqa: F401

        FilePolicy = _load_file_policy_model()

        src = ManifestFilePolicy.model_validate(mpolicy).to_orm_values(
            Destination.GIT_SYNC
        ).direct
        policy_id = UUID(src["id"])
        org_id = UUID(src["organization_id"]) if src["organization_id"] else None
        solution_id_val = UUID(src["solution_id"]) if src.get("solution_id") else None
        # Natural key includes solution_id so org and solution rows at the same
        # (org, location, path) prefix are not conflated.  Matches the cache key
        # populated above and the Task-14 partial-unique index predicate.
        natural = (org_id, src["location"], src["path"], solution_id_val)
        policy_document = {"policies": src["policies"]}
        now = datetime.now(timezone.utc)

        # ORDERING NOTE (Task 10): _resolve_policy_rule will run BEFORE this
        # validation in the import ordering, so manifest-shipped rules will
        # already exist in the DB by the time we reach this check. Until Task 10
        # lands, only pre-existing rules (built-ins or already imported) resolve.
        #
        # Fail closed: resolve $ref entries against real rules. Validate on a
        # deep copy so the WRITTEN policy_document retains {"$ref": "name"} form
        # (resolve_policy_refs mutates in-place).
        from src.models.contracts.policies import FilePolicies
        from shared.policy_rules import (
            PolicyRuleDomainMismatch,
            PolicyRuleNotFound,
            resolve_policy_refs,
        )
        from src.repositories.policy_rule import PolicyRuleRepository

        file_policy_model = FilePolicies.model_validate(policy_document)
        ref_repo = PolicyRuleRepository(self.db, org_id=org_id, is_superuser=True)
        try:
            await resolve_policy_refs(
                file_policy_model.model_copy(deep=True),
                repo=ref_repo,
                action_domain="file",
            )
        except (PolicyRuleNotFound, PolicyRuleDomainMismatch) as exc:
            raise ValueError(
                f"file policy {src['location']!r}/{src['path']!r} ref unresolvable: {exc}"
            ) from exc

        if cache is not None:
            existing_by_natural = cache["file_policy_by_natural"].get(natural)
        else:
            # natural_q matches the Task-14 partial-unique index: solution_id is
            # included so org rows and solution rows at the same prefix are
            # addressed independently.
            natural_q = select(FilePolicy.id).where(
                FilePolicy.organization_id == org_id,
                FilePolicy.location == src["location"],
                FilePolicy.path == src["path"],
                FilePolicy.solution_id == solution_id_val,
            )
            existing_by_natural = (
                await self.db.execute(natural_q)
            ).scalar_one_or_none()

        if existing_by_natural is not None:
            await self.db.execute(
                update(FilePolicy)
                .where(FilePolicy.id == existing_by_natural)
                .values(
                    id=policy_id,
                    policies=policy_document,
                    updated_at=now,
                )
            )
            return []

        if cache is not None:
            existing_by_id = policy_id if policy_id in cache["file_policy_ids"] else None
        else:
            existing_by_id = (
                await self.db.execute(
                    select(FilePolicy.id).where(FilePolicy.id == policy_id)
                )
            ).scalar_one_or_none()

        if existing_by_id is not None:
            await self.db.execute(
                update(FilePolicy)
                .where(FilePolicy.id == policy_id)
                .values(
                    organization_id=org_id,
                    location=src["location"],
                    path=src["path"],
                    policies=policy_document,
                    solution_id=solution_id_val,
                    updated_at=now,
                )
            )
            return []

        stmt = insert(FilePolicy).values(
            id=policy_id,
            organization_id=org_id,
            location=src["location"],
            path=src["path"],
            policies=policy_document,
            solution_id=solution_id_val,
            created_by=None,
        ).on_conflict_do_nothing()
        await self.db.execute(stmt)

        return []

    async def _resolve_file_locations(
        self,
        manifest: "Manifest",
        *,
        install_id: "UUID",
    ) -> None:
        from src.services.solutions.file_locations import (
            reconcile_solution_file_locations,
        )

        await reconcile_solution_file_locations(
            self.db,
            install_id,
            manifest.files.locations,
        )

    async def _resolve_solution_files(
        self,
        manifest: "Manifest",
        *,
        install_id: "UUID",
        sidecar_content: "Any | None",
    ) -> None:
        """Write solution-owned file sidecars from the encrypted bundle.

        Called AFTER entity resolution, BEFORE finalize.

        Behaviour:
        - When ``sidecar_content`` is ``None`` (no encrypted tier): no-op.
          This happens for shareable (no-password) bundles that carry no files.
        - When ``manifest.solution_files`` is empty: no-op even if the sidecar
          has bytes (nothing declared → nothing written).
        - FAIL CLOSED: every entry in ``manifest.solution_files`` MUST have
          matching bytes in ``sidecar_content``. If any entry is missing, the
          entire import raises before writing a single file — no partial writes.

        ``mode`` is always ``"replace"`` here (manifest import is a full-replace
        install path). The NO-MIRROR contract (files absent from the bundle
        survive) is preserved by the caller — nothing here deletes existing files.
        """
        if not manifest.solution_files:
            return

        if sidecar_content is None:
            return

        from src.services.solution_files import write_solution_file
        import base64 as _b64

        # Build lookup: (location, path) → dict entry from sidecar
        sidecar_by_key: dict[tuple[str, str], dict] = {
            (sf["location"], sf["path"]): sf
            for sf in sidecar_content.solution_files
        }

        # FAIL CLOSED: verify ALL manifest entries have sidecar bytes FIRST
        for mf in manifest.solution_files:
            key = (mf.location, mf.path)
            if key not in sidecar_by_key:
                raise ValueError(
                    f"solution file {mf.path!r} is in the manifest index but has no "
                    f"matching sidecar bytes — refusing partial import (fail closed)"
                )
            entry = sidecar_by_key[key]
            if not entry.get("content_b64"):
                raise ValueError(
                    f"solution file {mf.path!r} sidecar entry has no content_b64 "
                    f"— refusing partial import (fail closed)"
                )

        # All entries validated — now write
        for mf in manifest.solution_files:
            entry = sidecar_by_key[(mf.location, mf.path)]
            content = _b64.b64decode(entry["content_b64"])
            await write_solution_file(
                self.db, install_id, mf.location, mf.path, content, mode="replace"
            )

    async def _resolve_custom_claim(self, claim_name: str, mclaim, cache: dict | None = None) -> "list[SyncOp]":
        """Resolve a custom claim from manifest into the DB.

        Uses upsert-by-natural-key ``(organization_id, name)`` first so importing
        the same portable claim into another environment preserves existing rows
        and then realigns the DB id to the manifest UUID.
        """
        from uuid import UUID

        from sqlalchemy import update
        from sqlalchemy.dialects.postgresql import insert

        from src.models.orm.custom_claims import CustomClaim
        from src.services.sync_ops import SyncOp  # noqa: F401

        from bifrost.manifest_codec import Destination

        fields = mclaim.to_orm_values(Destination.GIT_SYNC).direct
        claim_id = UUID(fields["id"])
        # Workspace imports carry global claims (organization_id None); ``== None``
        # never matches in SQL, so the fallback lookup uses IS NULL explicitly.
        org_raw = fields["organization_id"]
        org_id = UUID(org_raw) if org_raw else None

        if cache is not None:
            existing_by_natural = cache["claim_by_natural"].get((claim_name, org_id))
        else:
            org_clause = (
                CustomClaim.organization_id.is_(None)
                if org_id is None
                else CustomClaim.organization_id == org_id
            )
            natural_q = select(CustomClaim.id).where(
                CustomClaim.name == claim_name,
                org_clause,
            )
            existing_by_natural = (await self.db.execute(natural_q)).scalar_one_or_none()
        now = datetime.now(timezone.utc)
        query = fields["query"]

        if existing_by_natural is not None:
            # Keep the DB-assigned id stable. Claims are referenced by
            # (org_id, name) everywhere (policies, manifest dependency graph),
            # so realigning the PK to match a foreign manifest UUID would
            # invalidate any in-flight ORM identity map without buying us
            # anything. Matches the upsert pattern in _resolve_config /
            # _resolve_integration.
            await self.db.execute(
                update(CustomClaim)
                .where(CustomClaim.id == existing_by_natural)
                .values(
                    name=claim_name,
                    description=fields["description"],
                    organization_id=org_id,
                    type=fields["type"],
                    query=query,
                    updated_at=now,
                )
            )
            return []

        if cache is not None:
            existing_by_id = claim_id if claim_id in cache["claim_ids"] else None
        else:
            existing_by_id = (
                await self.db.execute(
                    select(CustomClaim.id).where(CustomClaim.id == claim_id)
                )
            ).scalar_one_or_none()

        if existing_by_id is not None:
            await self.db.execute(
                update(CustomClaim)
                .where(CustomClaim.id == claim_id)
                .values(
                    name=claim_name,
                    description=fields["description"],
                    organization_id=org_id,
                    type=fields["type"],
                    query=query,
                    updated_at=now,
                )
            )
            return []

        stmt = insert(CustomClaim).values(
            id=claim_id,
            name=claim_name,
            description=fields["description"],
            organization_id=org_id,
            type=fields["type"],
            query=query,
        ).on_conflict_do_nothing()
        await self.db.execute(stmt)

        return []

    async def _resolve_event_source(self, es_name: str, mes, imported_wf_ids: set[str] | None = None) -> "list[SyncOp]":
        """Resolve an event source + subscriptions from manifest into SyncOps.

        Event sources use PostgreSQL ON CONFLICT upserts (PostgreSQL-specific
        constructs); executed directly here, returning empty ops list.

        imported_wf_ids: set of workflow UUIDs (as strings) that were actually
        imported (file existed on disk). Subscriptions referencing workflows
        not in this set are skipped to avoid FK violations.
        """
        from uuid import UUID

        from sqlalchemy.dialects.postgresql import insert

        from src.models.orm.events import EventSource, EventSubscription, ScheduleSource, WebhookSource
        from src.services.sync_ops import SyncOp  # noqa: F401

        from bifrost.manifest_codec import Destination

        es_id = UUID(mes.id)

        # Source parent field dict from the model; fix up organization_id to UUID and
        # name to the manifest key (resolver owns the upsert logic below).
        _direct = mes.to_orm_values(Destination.GIT_SYNC).direct
        es_org_id = UUID(_direct["organization_id"]) if _direct.get("organization_id") else None

        # Upsert event source
        stmt = insert(EventSource).values(
            id=es_id,
            name=es_name,
            source_type=_direct["source_type"],
            event_type=_direct["event_type"],
            organization_id=es_org_id,
            is_active=_direct["is_active"],
            created_by="git-sync",
        ).on_conflict_do_update(
            index_elements=["id"],
            set_={
                "name": es_name,
                "source_type": _direct["source_type"],
                "event_type": _direct["event_type"],
                "organization_id": es_org_id,
                "is_active": _direct["is_active"],
                "updated_at": datetime.now(timezone.utc),
            },
        )
        await self.db.execute(stmt)

        # Upsert schedule source if applicable
        if mes.source_type == "schedule" and mes.cron_expression:
            overlap_policy = mes.overlap_policy or "skip"
            sched_stmt = insert(ScheduleSource).values(
                event_source_id=es_id,
                cron_expression=mes.cron_expression,
                timezone=mes.timezone or "UTC",
                enabled=mes.schedule_enabled if mes.schedule_enabled is not None else True,
                overlap_policy=overlap_policy,
            ).on_conflict_do_update(
                index_elements=["event_source_id"],
                set_={
                    "cron_expression": mes.cron_expression,
                    "timezone": mes.timezone or "UTC",
                    "enabled": mes.schedule_enabled if mes.schedule_enabled is not None else True,
                    "overlap_policy": overlap_policy,
                    "updated_at": datetime.now(timezone.utc),
                },
            )
            await self.db.execute(sched_stmt)

        # Upsert webhook source if applicable (external state left empty)
        if mes.source_type == "webhook":
            wh_stmt = insert(WebhookSource).values(
                event_source_id=es_id,
                adapter_name=mes.adapter_name,
                integration_id=UUID(mes.webhook_integration_id) if mes.webhook_integration_id else None,
                config=mes.webhook_config or {},
                rate_limit_per_minute=mes.rate_limit_per_minute,
                rate_limit_window_seconds=mes.rate_limit_window_seconds,
                rate_limit_enabled=mes.rate_limit_enabled,
            ).on_conflict_do_update(
                index_elements=["event_source_id"],
                set_={
                    "adapter_name": mes.adapter_name,
                    "integration_id": UUID(mes.webhook_integration_id) if mes.webhook_integration_id else None,
                    "config": mes.webhook_config or {},
                    "rate_limit_per_minute": mes.rate_limit_per_minute,
                    "rate_limit_window_seconds": mes.rate_limit_window_seconds,
                    "rate_limit_enabled": mes.rate_limit_enabled,
                    "updated_at": datetime.now(timezone.utc),
                },
            )
            await self.db.execute(wh_stmt)

        # Sync subscriptions: upsert each
        # workflow_id may be a UUID string, a path::function_name portable ref, or a name
        for msub in mes.subscriptions:
            target_type = getattr(msub, "target_type", "workflow") or "workflow"

            wf_id: UUID | None = None
            agent_id: UUID | None = None

            if target_type == "agent":
                # Agent-targeted subscription
                if msub.agent_id:
                    try:
                        agent_id = UUID(msub.agent_id)
                    except ValueError:
                        logger.warning(
                            f"Event subscription {msub.id}: invalid agent_id "
                            f"'{msub.agent_id}', skipping"
                        )
                        continue
                else:
                    logger.warning(
                        f"Event subscription {msub.id}: target_type='agent' but "
                        f"no agent_id, skipping"
                    )
                    continue
            else:
                # Workflow-targeted subscription
                try:
                    wf_id = UUID(msub.workflow_id) if msub.workflow_id else None
                except (ValueError, AttributeError) as e:
                    # Non-UUID workflow_id (portable ref) — falls through to path::func resolution below
                    logger.debug(f"workflow_id {msub.workflow_id!r} is not a UUID, will resolve as portable ref: {e}")

                # For UUID workflow refs: skip if that workflow wasn't imported
                if wf_id is not None and imported_wf_ids is not None and msub.workflow_id not in imported_wf_ids:
                    logger.warning(
                        f"Event subscription {msub.id}: workflow {msub.workflow_id} "
                        f"not imported (file missing?), skipping"
                    )
                    continue

                if wf_id is None and msub.workflow_id:
                    # Try path::function_name or name resolution
                    resolved = await self._resolve_workflow_ref(msub.workflow_id)
                    if resolved is None:
                        logger.warning(
                            f"Event subscription {msub.id}: could not resolve workflow ref "
                            f"'{msub.workflow_id}', skipping"
                        )
                        continue
                    wf_id = resolved

                if wf_id is None:
                    logger.warning(
                        f"Event subscription {msub.id}: target_type='workflow' but "
                        f"no workflow_id, skipping"
                    )
                    continue

            sub_stmt = insert(EventSubscription).values(
                id=UUID(msub.id),
                event_source_id=es_id,
                target_type=target_type,
                workflow_id=wf_id,
                agent_id=agent_id,
                event_type=msub.event_type,
                filter_expression=msub.filter_expression,
                input_mapping=msub.input_mapping,
                is_active=msub.is_active,
                created_by="git-sync",
            ).on_conflict_do_update(
                index_elements=["id"],
                set_={
                    "event_source_id": es_id,
                    "target_type": target_type,
                    "workflow_id": wf_id,
                    "agent_id": agent_id,
                    "event_type": msub.event_type,
                    "filter_expression": msub.filter_expression,
                    "input_mapping": msub.input_mapping,
                    "is_active": msub.is_active,
                    "updated_at": datetime.now(timezone.utc),
                },
            )
            await self.db.execute(sub_stmt)

        return []

    async def _resolve_mcp_server(self, server_name: str, mserver) -> None:
        """Resolve an MCP server template from manifest by UUID upsert.

        Always upserts on the UUID — never the natural key. This avoids the
        ``_resolve_integration`` cache bug filed as
        jackmusick/bifrost#148: name-keyed upserts collide with cascade-
        migrated rows that share a name across orgs.
        """
        from uuid import UUID

        from sqlalchemy.dialects.postgresql import insert

        from bifrost.manifest_codec import Destination
        from src.models.orm.external_mcp import MCPServer

        vals = mserver.to_orm_values(Destination.GIT_SYNC).direct
        server_id = UUID(vals["id"])
        oauth_provider_id = UUID(vals["oauth_provider_id"]) if vals["oauth_provider_id"] else None
        organization_id = UUID(vals["organization_id"]) if vals["organization_id"] else None

        if oauth_provider_id is not None:
            from src.models.orm.oauth import OAuthProvider

            provider = await self.db.get(OAuthProvider, oauth_provider_id)
            if provider is None or provider.integration_id is not None:
                raise ValueError(
                    f"MCP server {server_name!r} must reference an independent MCP OAuth provider"
                )

        stmt = insert(MCPServer).values(
            id=server_id,
            name=server_name,
            server_url=vals["server_url"],
            connection_fields=vals["connection_fields"],
            allow_personal_connections=vals["allow_personal_connections"],
            oauth_provider_id=oauth_provider_id,
            redirect_url=vals["redirect_url"],
            discovery_metadata=vals["discovery_metadata"],
            organization_id=organization_id,
            is_active=vals["is_active"],
        ).on_conflict_do_update(
            index_elements=["id"],
            set_={
                "name": server_name,
                "server_url": vals["server_url"],
                "connection_fields": vals["connection_fields"],
                "allow_personal_connections": vals["allow_personal_connections"],
                "oauth_provider_id": oauth_provider_id,
                "redirect_url": vals["redirect_url"],
                "discovery_metadata": vals["discovery_metadata"],
                "organization_id": organization_id,
                "is_active": vals["is_active"],
                "updated_at": datetime.now(timezone.utc),
            },
        )
        await self.db.execute(stmt)

    async def _resolve_mcp_connection(
        self,
        connection_id: str,
        mconn,
        imported_server_ids: set[str],
        *,
        server_id: str,
    ) -> None:
        """Resolve an MCP client or organization connection from manifest by UUID upsert.

        Skips connections whose parent server wasn't imported in this run
        to avoid FK violations (mirrors the workflow-skip pattern in
        ``_resolve_event_source``).

        ``encrypted_client_secret`` is NEVER carried in the manifest —
        existing rows keep the previously-stored secret on update; new rows
        get an empty placeholder that the connect-popup OAuth flow must
        overwrite before the connection can be used.
        """
        from uuid import UUID

        from sqlalchemy.dialects.postgresql import insert

        from src.models.orm.external_mcp import (
            MCPConnection,
            MCPConnectionTool,
        )

        if server_id not in imported_server_ids:
            logger.warning(
                f"MCP connection {connection_id}: parent server {server_id} "
                f"not imported, skipping"
            )
            return

        conn_uuid = UUID(connection_id)
        org_uuid = UUID(mconn.organization_id) if mconn.organization_id else None
        # Older files omit these fields. Preserve the local authentication
        # policy on updates and let column defaults apply on first import.
        policy = mconn.model_dump(include={"token_endpoint_auth_method", "use_personal_connections"}, exclude_none=True)
        server_uuid = UUID(server_id)

        # Insert: empty secret placeholder (the connect popup must overwrite).
        # Update: keep existing encrypted_client_secret intact.
        stmt = insert(MCPConnection).values(
            **policy,
            id=conn_uuid,
            server_id=server_uuid,
            organization_id=org_uuid,
            client_id=mconn.client_id,
            encrypted_client_secret="",
            server_url_override=mconn.server_url_override,
            connection_field_overrides=mconn.connection_field_overrides,
            available_in_chat=mconn.available_in_chat,
            available_to_autonomous=mconn.available_to_autonomous,
            service_oauth_token_id=(
                UUID(mconn.service_oauth_token_id)
                if mconn.service_oauth_token_id
                else None
            ),
        ).on_conflict_do_update(
            index_elements=["id"],
            set_={
                **policy,
                "client_id": mconn.client_id,
                "server_url_override": mconn.server_url_override,
                "connection_field_overrides": mconn.connection_field_overrides,
                "available_in_chat": mconn.available_in_chat,
                "available_to_autonomous": mconn.available_to_autonomous,
                "service_oauth_token_id": (
                    UUID(mconn.service_oauth_token_id)
                    if mconn.service_oauth_token_id
                    else None
                ),
                "updated_at": datetime.now(timezone.utc),
            },
            # A stored client secret and grants belong to their original scope.
            where=(MCPConnection.server_id == server_uuid)
            & MCPConnection.organization_id.is_not_distinct_from(org_uuid),
        ).returning(MCPConnection.id)
        if (await self.db.execute(stmt)).scalar_one_or_none() is None:
            raise ValueError("Cannot move an MCP connection to another server or organization")

        # Upsert each tool by (connection_id, tool_name) — that's the
        # unique constraint on the catalog table.
        for mtool in mconn.tools:
            tool_stmt = insert(MCPConnectionTool).values(
                connection_id=conn_uuid,
                tool_name=mtool.tool_name,
                tool_schema=mtool.tool_schema,
                enabled=mtool.enabled,
                disabled_reason=mtool.disabled_reason,
                last_seen_at=datetime.now(timezone.utc),
            ).on_conflict_do_update(
                index_elements=["connection_id", "tool_name"],
                set_={
                    "tool_schema": mtool.tool_schema,
                    "enabled": mtool.enabled,
                    "disabled_reason": mtool.disabled_reason,
                    "last_seen_at": datetime.now(timezone.utc),
                    "updated_at": datetime.now(timezone.utc),
                },
            )
            await self.db.execute(tool_stmt)

    def _resolve_form(self, mform, content: bytes) -> "list[SyncOp]":
        """Resolve form metadata from manifest into SyncOps.

        The FormIndexer call (content parsing) is a side-effect performed in
        _import_all_entities, not here. This method only handles metadata ops.
        """
        from uuid import UUID

        from src.models.orm.forms import Form, FormRole
        from src.services.sync_ops import SyncOp, SyncRoles, Upsert  # noqa: F401

        data = yaml.safe_load(content.decode("utf-8"))
        if not data:
            return []

        org_id = UUID(mform.organization_id) if mform.organization_id else None
        form_id = UUID(mform.id)
        ops: list[SyncOp] = []

        # Global forms are first-class workspace content too.  The old guard
        # silently dropped them because ``None`` is falsy.
        form_values: dict = {
            "name": data.get("name", ""),
            "is_active": True,
            "created_by": "git-sync",
            "organization_id": org_id,
        }
        if mform.access_level is not None:
            form_values["access_level"] = mform.access_level
        ops.append(Upsert(
            model=Form,
            id=form_id,
            values=form_values,
            match_on="id",
        ))

        # Role sync op (FormRole.assigned_by is NOT NULL — pass via extra_fields).
        # Fire on present-empty too, to clear bindings (B3; see _resolve_workflow).
        if not self._skip_role_sync and getattr(mform, "roles", None) is not None:
            role_ids = {UUID(r) for r in mform.roles}
            ops.append(SyncRoles(
                junction_model=FormRole,
                entity_fk="form_id",
                entity_id=form_id,
                role_ids=role_ids,
                extra_fields={"assigned_by": "git-sync"},
            ))

        return ops

    def _resolve_agent(self, magent, content: bytes) -> "list[SyncOp]":
        """Resolve agent metadata from manifest into SyncOps.

        The AgentIndexer call (content parsing) is a side-effect performed in
        _import_all_entities, not here. This method only handles metadata ops.
        """
        from uuid import UUID

        from src.models.orm.agents import Agent, AgentRole
        from src.services.sync_ops import SyncOp, SyncRoles, Upsert  # noqa: F401

        data = yaml.safe_load(content.decode("utf-8"))
        if not data:
            return []

        org_id = UUID(magent.organization_id) if magent.organization_id else None
        agent_id = UUID(magent.id)
        ops: list[SyncOp] = []

        # Global agents are first-class workspace content too.  The old guard
        # silently dropped them because ``None`` is falsy.
        agent_values: dict = {
            "name": data.get("name", ""),
            "system_prompt": data.get("system_prompt", ""),
            "is_active": True,
            "created_by": "git-sync",
            "organization_id": org_id,
            "max_iterations": data.get("max_iterations"),
            "max_token_budget": data.get("max_token_budget"),
        }
        if magent.access_level is not None:
            agent_values["access_level"] = magent.access_level
        ops.append(Upsert(
            model=Agent,
            id=agent_id,
            values=agent_values,
            match_on="id",
        ))

        # Role sync op (AgentRole.assigned_by is NOT NULL — pass via extra_fields).
        # Fire on present-empty too, to clear bindings (B3; see _resolve_workflow).
        if not self._skip_role_sync and getattr(magent, "roles", None) is not None:
            role_ids = {UUID(r) for r in magent.roles}
            ops.append(SyncRoles(
                junction_model=AgentRole,
                entity_fk="agent_id",
                entity_id=agent_id,
                role_ids=role_ids,
                extra_fields={"assigned_by": "git-sync"},
            ))

        return ops
