"""Organization filter types for resolved scopes."""

from enum import Enum


class OrgFilterType(Enum):
    """Types of organization filtering."""

    ALL = "all"
    GLOBAL_ONLY = "global"
    ORG_ONLY = "org_only"
    ORG_PLUS_GLOBAL = "org"
