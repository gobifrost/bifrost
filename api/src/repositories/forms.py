"""
Form Repository

Repository for Form CRUD operations with organization scoping and role-based access.
"""

from sqlalchemy import select
from sqlalchemy.orm import defer, selectinload

from src.models import Form as FormORM
from src.models.orm.forms import FormRole
from src.repositories.org_scoped import OrgScopedRepository


class FormRepository(OrgScopedRepository[FormORM]):
    """
    Form repository using OrgScopedRepository.

    Forms use the CASCADE scoping pattern for org users:
    - Org-specific forms + global (NULL org_id) forms

    Role-based access control:
    - Forms with access_level="role_based" require user to have a role assigned
    - Forms with access_level="authenticated" are accessible to any authenticated user
    """

    model = FormORM
    role_table = FormRole
    role_entity_id_column = "form_id"

    async def list_forms(
        self,
        active_only: bool = True,
    ) -> list[FormORM]:
        """
        List forms with cascade scoping and role-based access.

        Uses the base class scoping and role checking automatically.
        Eager-loads the fields relationship for efficient access.

        Args:
            active_only: If True, only return active forms

        Returns:
            List of Form ORM objects with fields eager-loaded
        """
        # Build base query with cascade scoping
        query = select(self.model).options(
            selectinload(self.model.fields),
            defer(self.model.logo_data),
            defer(self.model.logo_thumbnail_data),
        )
        query = self._apply_cascade_scope(query)

        if active_only:
            query = query.where(self.model.is_active.is_(True))

        query = query.order_by(self.model.name)

        result = await self.session.execute(query)
        entities = list(result.scalars().all())

        # Filter by role access for non-superusers with role-based entities
        if not self.is_superuser:
            accessible = []
            for entity in entities:
                if await self._can_access_entity(entity):
                    accessible.append(entity)
            return accessible

        return entities
