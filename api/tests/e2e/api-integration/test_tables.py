"""
Integration tests for Tables API.

Tests table and document endpoints with real PostgreSQL database.
These tests require PostgreSQL to be running (via docker-compose.test.yml).
"""

import pytest
import pytest_asyncio
import unicodedata
from uuid import uuid4

from sqlalchemy import select, true
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.orm.tables import Document
from src.models.orm.organizations import Organization
from src.repositories.tables import TableRepository
from shared.table_documents import DocumentRepository


@pytest_asyncio.fixture
async def test_org(db_session: AsyncSession):
    """Create a real organization for test isolation."""
    org = Organization(
        id=uuid4(),
        name=f"Test Org {uuid4().hex[:8]}",
        domain=f"test-{uuid4().hex[:8]}.example.com",
        created_by="test@example.com",
    )
    db_session.add(org)
    await db_session.commit()
    await db_session.refresh(org)
    return org


@pytest.fixture
def test_user_email():
    """Test user email."""
    return "test@example.com"


class TestTableRepositoryIntegration:
    """Integration tests for TableRepository with real PostgreSQL."""

    @pytest.mark.asyncio
    async def test_create_and_get_table(self, db_session: AsyncSession, test_org, test_user_email):
        """Test creating and retrieving a table."""
        repo = TableRepository(db_session, test_org.id)

        from src.models.contracts.tables import TableCreate
        table_data = TableCreate(
            name=f"test_customers_{uuid4().hex[:8]}",
            description="Customer records",
            schema={"type": "object", "properties": {"name": {"type": "string"}}},
        )

        table = await repo.create_table(table_data, created_by=test_user_email)

        assert table.id is not None
        assert table.name == table_data.name
        assert table.description == "Customer records"
        assert table.organization_id == test_org.id

        # Retrieve table
        retrieved = await repo.get_by_name(table_data.name)
        assert retrieved is not None
        assert retrieved.id == table.id

    @pytest.mark.asyncio
    async def test_list_tables(self, db_session: AsyncSession, test_org, test_user_email):
        """Test listing tables."""
        repo = TableRepository(db_session, test_org.id)

        from src.models.contracts.tables import TableCreate
        for i in range(3):
            table_data = TableCreate(
                name=f"test_table_{uuid4().hex[:8]}_{i}",
                description=f"Test table {i}",
            )
            await repo.create_table(table_data, created_by=test_user_email)

        tables = await repo.list_tables()
        assert len(tables) >= 3

    @pytest.mark.asyncio
    async def test_update_table(self, db_session: AsyncSession, test_org, test_user_email):
        """Test updating a table."""
        repo = TableRepository(db_session, test_org.id)

        from src.models.contracts.tables import TableCreate, TableUpdate
        table_data = TableCreate(
            name=f"test_update_{uuid4().hex[:8]}",
            description="Original description",
        )
        await repo.create_table(table_data, created_by=test_user_email)

        update_data = TableUpdate(
            description="Updated description",
            schema={"type": "object"},
        )
        table = await repo.get_by_name(table_data.name)
        assert table is not None
        updated = await repo.update_table(table.id, update_data)

        assert updated is not None
        assert updated.description == "Updated description"
        assert updated.schema == {"type": "object"}

    @pytest.mark.asyncio
    async def test_delete_table(self, db_session: AsyncSession, test_org, test_user_email):
        """Test deleting a table."""
        repo = TableRepository(db_session, test_org.id)

        from src.models.contracts.tables import TableCreate
        table_data = TableCreate(
            name=f"test_delete_{uuid4().hex[:8]}",
        )
        table = await repo.create_table(table_data, created_by=test_user_email)

        success = await repo.delete_table(table.id)
        assert success is True

        retrieved = await repo.get_by_name(table_data.name)
        assert retrieved is None

    @pytest.mark.asyncio
    async def test_duplicate_table_name_raises_error(self, db_session: AsyncSession, test_org, test_user_email):
        """Test that creating a table with duplicate name raises error."""
        repo = TableRepository(db_session, test_org.id)

        from src.models.contracts.tables import TableCreate
        table_name = f"test_duplicate_{uuid4().hex[:8]}"
        table_data = TableCreate(name=table_name)

        await repo.create_table(table_data, created_by=test_user_email)

        with pytest.raises(ValueError, match="already exists"):
            await repo.create_table(table_data, created_by=test_user_email)


class TestDocumentRepositoryIntegration:
    """Integration tests for DocumentRepository with real PostgreSQL."""

    @pytest_asyncio.fixture
    async def test_table(self, db_session: AsyncSession, test_org, test_user_email):
        """Create a test table for document operations."""
        repo = TableRepository(db_session, test_org.id)

        from src.models.contracts.tables import TableCreate
        table_data = TableCreate(
            name=f"test_documents_{uuid4().hex[:8]}",
        )
        table = await repo.create_table(table_data, created_by=test_user_email)
        return table

    @pytest.mark.asyncio
    async def test_insert_and_get_document(self, db_session: AsyncSession, test_table, test_user_email):
        """Test inserting and retrieving a document."""
        doc_repo = DocumentRepository(db_session, test_table)

        doc_data = {"name": "Acme Corp", "email": "info@acme.com", "status": "active"}
        doc = await doc_repo.insert(doc_data, created_by=test_user_email)

        assert doc.id is not None
        assert doc.data["name"] == "Acme Corp"
        assert doc.created_by == test_user_email

        retrieved = await doc_repo.get(doc.id)
        assert retrieved is not None
        assert retrieved.data["email"] == "info@acme.com"

    @pytest.mark.asyncio
    async def test_update_document(self, db_session: AsyncSession, test_table, test_user_email):
        """Test updating a document (partial update)."""
        doc_repo = DocumentRepository(db_session, test_table)

        doc = await doc_repo.insert(
            {"name": "Acme", "status": "active"},
            created_by=test_user_email,
        )

        updated = await doc_repo.update(
            doc.id,
            {"status": "inactive", "notes": "Churned"},
            updated_by=test_user_email,
        )

        assert updated is not None
        assert updated.data["name"] == "Acme"
        assert updated.data["status"] == "inactive"
        assert updated.data["notes"] == "Churned"

    @pytest.mark.asyncio
    async def test_delete_document(self, db_session: AsyncSession, test_table, test_user_email):
        """Test deleting a document."""
        doc_repo = DocumentRepository(db_session, test_table)

        doc = await doc_repo.insert({"name": "ToDelete"}, created_by=test_user_email)

        success = await doc_repo.delete(doc.id)
        assert success is True

        retrieved = await doc_repo.get(doc.id)
        assert retrieved is None

    @pytest.mark.asyncio
    async def test_query_documents_with_filter(self, db_session: AsyncSession, test_table, test_user_email):
        """Test querying documents with filter."""
        doc_repo = DocumentRepository(db_session, test_table)

        await doc_repo.insert({"name": "Active1", "status": "active"}, created_by=test_user_email)
        await doc_repo.insert({"name": "Active2", "status": "active"}, created_by=test_user_email)
        await doc_repo.insert({"name": "Inactive", "status": "inactive"}, created_by=test_user_email)

        from src.models.contracts.tables import DocumentQuery
        query = DocumentQuery(where={"status": "active"})
        documents, total = await doc_repo.query(query)

        assert total == 2
        assert all(d.data["status"] == "active" for d in documents)

    @pytest.mark.asyncio
    async def test_query_documents_with_pagination(self, db_session: AsyncSession, test_table, test_user_email):
        """Test querying documents with pagination."""
        doc_repo = DocumentRepository(db_session, test_table)

        for i in range(10):
            await doc_repo.insert({"index": i, "name": f"Doc{i}"}, created_by=test_user_email)

        from src.models.contracts.tables import DocumentQuery
        query = DocumentQuery(limit=3, offset=0)
        documents, total = await doc_repo.query(query)

        assert total == 10
        assert len(documents) == 3

        query = DocumentQuery(limit=3, offset=3)
        documents, total = await doc_repo.query(query)

        assert total == 10
        assert len(documents) == 3

    @pytest.mark.asyncio
    async def test_query_documents_by_actual_id_cursor_and_prefix(
        self, db_session: AsyncSession, test_table, test_user_email
    ):
        """Document-ID pagination must not read or sort by ``data.id``."""
        doc_repo = DocumentRepository(db_session, test_table)
        await doc_repo.insert(
            {"id": "json-z", "label": "first"},
            created_by=test_user_email,
            doc_id="tenant-a|001",
        )
        await doc_repo.insert(
            {"id": "json-a", "label": "second"},
            created_by=test_user_email,
            doc_id="tenant-a|002",
        )
        await doc_repo.insert(
            {"id": "json-m", "label": "other tenant"},
            created_by=test_user_email,
            doc_id="tenant-b|001",
        )

        from src.models.contracts.tables import DocumentQuery

        first_page, total = await doc_repo.query(
            DocumentQuery(
                document_id_prefix="tenant-a|",
                limit=1,
                skip_count=True,
            )
        )
        assert [doc.id for doc in first_page] == ["tenant-a|001"]
        assert total == -1

        unbounded_page, _ = await doc_repo.query(
            DocumentQuery(after_document_id="", limit=10, skip_count=True)
        )
        assert [doc.id for doc in unbounded_page] == [
            "tenant-a|001",
            "tenant-a|002",
            "tenant-b|001",
        ]

        second_page, total = await doc_repo.query(
            DocumentQuery(
                document_id_prefix="tenant-a|",
                after_document_id=first_page[-1].id,
                limit=10,
                skip_count=True,
            )
        )
        assert [doc.id for doc in second_page] == ["tenant-a|002"]
        assert total == -1

        legacy_json_query, _ = await doc_repo.query(
            DocumentQuery(where={"id": "json-a"}, order_by="id")
        )
        assert [doc.id for doc in legacy_json_query] == ["tenant-a|002"]

    @pytest.mark.asyncio
    async def test_query_documents_by_literal_id_prefix_across_keyset_pages(
        self, db_session: AsyncSession, test_table, test_user_email
    ):
        """Document-ID prefix pagination treats user prefixes as literal text."""
        doc_repo = DocumentRepository(db_session, test_table)
        target_prefix = "tenant%_A/folder\\caf\u00e9/"
        decomposed_prefix = "tenant%_A/folder\\cafe\u0301/"
        assert unicodedata.normalize("NFC", decomposed_prefix) == target_prefix
        assert decomposed_prefix != target_prefix

        target_ids = [f"{target_prefix}{i:03d}" for i in range(12)]
        denied_target_id = target_ids[6]
        allowed_target_ids = [
            doc_id for doc_id in target_ids if doc_id != denied_target_id
        ]
        requested_ids = [
            target_ids[0],
            target_ids[1],
            f"{target_prefix}404",
            *target_ids[2:],
        ]
        other_rows = [
            (f"{decomposed_prefix}000", "decomposed unicode"),
            ("tenantX_A/folder\\caf\u00e9/000", "percent wildcard decoy"),
            ("tenant%XA/folder\\caf\u00e9/000", "underscore wildcard decoy"),
            ("tenant%_A/folder/caf\u00e9/000", "slash decoy"),
            ("tenant%_A/folder/cafe\u0301/000", "slash decomposed decoy"),
        ]

        for doc_id in target_ids:
            await doc_repo.insert(
                {
                    "tenant": "target",
                    "doc_id": doc_id,
                    "policy": "deny" if doc_id == denied_target_id else "allow",
                },
                created_by=test_user_email,
                doc_id=doc_id,
            )
        for doc_id, label in other_rows:
            await doc_repo.insert(
                {"tenant": "other", "label": label},
                created_by=test_user_email,
                doc_id=doc_id,
            )

        other_table_repo = TableRepository(db_session, test_table.organization_id)
        from src.models.contracts.tables import DocumentQuery, TableCreate

        other_table = await other_table_repo.create_table(
            TableCreate(name=f"prefix_isolation_{uuid4().hex[:8]}"),
            created_by=test_user_email,
        )
        await DocumentRepository(db_session, other_table).insert(
            {"tenant": "target", "doc_id": f"{target_prefix}001"},
            created_by=test_user_email,
            doc_id=f"{target_prefix}001",
        )
        allow_policy = Document.data["policy"].astext == "allow"

        first_page, total = await doc_repo.query(
            DocumentQuery(
                document_id_prefix=target_prefix,
                document_ids=requested_ids,
                where={"tenant": "target"},
                limit=3,
                skip_count=True,
            ),
            extra_where=allow_policy,
        )
        assert total == -1
        assert [doc.id for doc in first_page] == allowed_target_ids[:3]

        middle_page, total = await doc_repo.query(
            DocumentQuery(
                document_id_prefix=target_prefix,
                after_document_id=first_page[-1].id,
                document_ids=requested_ids,
                where={"tenant": "target"},
                limit=3,
                skip_count=True,
            ),
            extra_where=allow_policy,
        )
        assert total == -1
        assert [doc.id for doc in middle_page] == allowed_target_ids[3:6]

        deep_page, total = await doc_repo.query(
            DocumentQuery(
                document_id_prefix=target_prefix,
                after_document_id=middle_page[-1].id,
                document_ids=requested_ids,
                where={"tenant": "target"},
                limit=3,
                skip_count=True,
            ),
            extra_where=allow_policy,
        )
        assert total == -1
        assert [doc.id for doc in deep_page] == allowed_target_ids[6:9]

        final_page, total = await doc_repo.query(
            DocumentQuery(
                document_id_prefix=target_prefix,
                after_document_id=deep_page[-1].id,
                document_ids=requested_ids,
                where={"tenant": "target"},
                limit=5,
                skip_count=True,
            ),
            extra_where=allow_policy,
        )
        assert total == -1
        assert [doc.id for doc in final_page] == allowed_target_ids[9:]
        paged_ids = [
            doc.id
            for page in [first_page, middle_page, deep_page, final_page]
            for doc in page
        ]
        assert paged_ids == allowed_target_ids
        assert len(paged_ids) == len(set(paged_ids))

        empty_page, total = await doc_repo.query(
            DocumentQuery(
                document_id_prefix=target_prefix,
                after_document_id=target_ids[-1],
                document_ids=requested_ids,
                where={"tenant": "target"},
                limit=2,
                skip_count=True,
            ),
            extra_where=allow_policy,
        )
        assert total == -1
        assert empty_page == []

        nonexistent_page, total = await doc_repo.query(
            DocumentQuery(
                document_id_prefix=f"{target_prefix}missing/",
                document_ids=requested_ids,
                where={"tenant": "target"},
                limit=2,
                skip_count=True,
            ),
            extra_where=allow_policy,
        )
        assert total == -1
        assert nonexistent_page == []

    @pytest.mark.asyncio
    async def test_query_documents_by_actual_document_ids(
        self, db_session: AsyncSession, test_table, test_user_email
    ):
        """Exact document IDs use the physical key and AND with JSON filters."""
        doc_repo = DocumentRepository(db_session, test_table)
        await doc_repo.insert(
            {"id": "json-a", "tenant_id": "tenant-a"},
            created_by=test_user_email,
            doc_id="physical-a",
        )
        await doc_repo.insert(
            {"id": "json-b", "tenant_id": "tenant-b"},
            created_by=test_user_email,
            doc_id="physical-b",
        )

        from src.models.contracts.tables import DocumentQuery

        documents, total = await doc_repo.query(
            DocumentQuery(
                document_ids=["physical-a", "missing", "physical-a", "physical-b"],
                where={"tenant_id": "tenant-a"},
                skip_count=True,
                limit=4,
            )
        )

        assert [doc.id for doc in documents] == ["physical-a"]
        assert total == -1

        empty, empty_total = await doc_repo.query(
            DocumentQuery(document_ids=[], skip_count=False)
        )
        assert empty == []
        assert empty_total == 0

    @pytest.mark.parametrize("document_ids", [[""], ["x" * 256], ["x"] * 1001])
    def test_document_ids_validation(self, document_ids):
        from pydantic import ValidationError
        from src.models.contracts.tables import DocumentQuery

        with pytest.raises(ValidationError):
            DocumentQuery(document_ids=document_ids)

    @pytest.mark.parametrize(
        "kwargs, message",
        [
            ({"order_by": "name"}, "order_by"),
            ({"order_dir": "desc"}, "ascending"),
            ({"offset": 1}, "offset"),
        ],
    )
    def test_document_id_pagination_rejects_incompatible_pagination(
        self, kwargs, message
    ):
        from pydantic import ValidationError
        from src.models.contracts.tables import DocumentQuery

        with pytest.raises(ValidationError, match=message):
            DocumentQuery(after_document_id="cursor", **kwargs)

    @pytest.mark.asyncio
    async def test_count_documents(self, db_session: AsyncSession, test_table, test_user_email):
        """Test counting documents."""
        doc_repo = DocumentRepository(db_session, test_table)

        await doc_repo.insert({"type": "a"}, created_by=test_user_email)
        await doc_repo.insert({"type": "a"}, created_by=test_user_email)
        await doc_repo.insert({"type": "b"}, created_by=test_user_email)

        total = await doc_repo.count()
        assert total >= 3

        count_a = await doc_repo.count(where={"type": "a"})
        assert count_a == 2

        count_b = await doc_repo.count(where={"type": "b"})
        assert count_b == 1


class TestDocumentQueryOperators:
    """Integration tests for document query filter operators."""

    @pytest_asyncio.fixture
    async def test_table_with_data(self, db_session: AsyncSession, test_org, test_user_email):
        """Create a test table with sample documents for query testing."""
        repo = TableRepository(db_session, test_org.id)

        from src.models.contracts.tables import TableCreate
        table_data = TableCreate(
            name=f"test_query_ops_{uuid4().hex[:8]}",
        )
        table = await repo.create_table(table_data, created_by=test_user_email)

        doc_repo = DocumentRepository(db_session, table)

        # Insert test documents with various data types
        await doc_repo.insert({"name": "Acme Corp", "status": "active", "amount": 100, "active": True}, created_by=test_user_email)
        await doc_repo.insert({"name": "Beta Inc", "status": "active", "amount": 200, "active": True}, created_by=test_user_email)
        await doc_repo.insert({"name": "Gamma LLC", "status": "inactive", "amount": 300, "active": False}, created_by=test_user_email)
        await doc_repo.insert({"name": "Delta Co", "status": "pending", "amount": 150, "active": True}, created_by=test_user_email)
        await doc_repo.insert({"name": "Acme Beta", "status": "active"}, created_by=test_user_email)  # No amount/active field

        return table

    @pytest.mark.asyncio
    async def test_contains_operator(self, db_session: AsyncSession, test_table_with_data):
        """Test contains operator for case-insensitive substring search."""
        doc_repo = DocumentRepository(db_session, test_table_with_data)

        from src.models.contracts.tables import DocumentQuery

        # Test contains (case-insensitive)
        query = DocumentQuery(where={"name": {"contains": "acme"}})
        documents, total = await doc_repo.query(query)
        assert total == 2  # "Acme Corp" and "Acme Beta"
        assert all("Acme" in d.data["name"] or "acme" in d.data["name"].lower() for d in documents)

        # Test contains with uppercase search
        query = DocumentQuery(where={"name": {"contains": "BETA"}})
        documents, total = await doc_repo.query(query)
        assert total == 2  # "Beta Inc" and "Acme Beta"

    @pytest.mark.asyncio
    async def test_starts_with_operator(self, db_session: AsyncSession, test_table_with_data):
        """Test starts_with operator."""
        doc_repo = DocumentRepository(db_session, test_table_with_data)

        from src.models.contracts.tables import DocumentQuery

        query = DocumentQuery(where={"name": {"starts_with": "Acme"}})
        documents, total = await doc_repo.query(query)
        assert total == 2  # "Acme Corp" and "Acme Beta"
        assert all(d.data["name"].startswith("Acme") for d in documents)

        # Test case-insensitivity
        query = DocumentQuery(where={"name": {"starts_with": "beta"}})
        documents, total = await doc_repo.query(query)
        assert total == 1  # "Beta Inc"

    @pytest.mark.asyncio
    async def test_ends_with_operator(self, db_session: AsyncSession, test_table_with_data):
        """Test ends_with operator."""
        doc_repo = DocumentRepository(db_session, test_table_with_data)

        from src.models.contracts.tables import DocumentQuery

        query = DocumentQuery(where={"name": {"ends_with": "Corp"}})
        documents, total = await doc_repo.query(query)
        assert total == 1  # "Acme Corp"
        assert documents[0].data["name"] == "Acme Corp"

        # Test case-insensitivity
        query = DocumentQuery(where={"name": {"ends_with": "inc"}})
        documents, total = await doc_repo.query(query)
        assert total == 1  # "Beta Inc"

    @pytest.mark.asyncio
    async def test_ne_operator(self, db_session: AsyncSession, test_table_with_data):
        """Test ne (not equals) operator."""
        doc_repo = DocumentRepository(db_session, test_table_with_data)

        from src.models.contracts.tables import DocumentQuery

        query = DocumentQuery(where={"status": {"ne": "active"}})
        documents, total = await doc_repo.query(query)
        assert total == 2  # "inactive" and "pending"
        assert all(d.data["status"] != "active" for d in documents)

    @pytest.mark.asyncio
    async def test_gt_gte_lt_lte_operators(self, db_session: AsyncSession, test_table_with_data):
        """Test comparison operators (gt, gte, lt, lte)."""
        doc_repo = DocumentRepository(db_session, test_table_with_data)

        from src.models.contracts.tables import DocumentQuery

        # Greater than
        query = DocumentQuery(where={"amount": {"gt": "150"}})
        documents, total = await doc_repo.query(query)
        assert total == 2  # 200 and 300

        # Greater than or equal
        query = DocumentQuery(where={"amount": {"gte": "150"}})
        documents, total = await doc_repo.query(query)
        assert total == 3  # 150, 200, 300

        # Less than
        query = DocumentQuery(where={"amount": {"lt": "200"}})
        documents, total = await doc_repo.query(query)
        assert total == 2  # 100 and 150

        # Less than or equal
        query = DocumentQuery(where={"amount": {"lte": "200"}})
        documents, total = await doc_repo.query(query)
        assert total == 3  # 100, 150, 200

    @pytest.mark.asyncio
    async def test_in_operator(self, db_session: AsyncSession, test_table_with_data):
        """Test in operator for matching values in a list."""
        doc_repo = DocumentRepository(db_session, test_table_with_data)

        from src.models.contracts.tables import DocumentQuery

        query = DocumentQuery(where={"status": {"in": ["active", "pending"]}})
        documents, total = await doc_repo.query(query)
        assert total == 4  # 3 active + 1 pending
        assert all(d.data["status"] in ["active", "pending"] for d in documents)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("is_null", [True, False])
    async def test_is_null_operator(self, db_session: AsyncSession, test_table_with_data, is_null):
        """Queries, counts and subscription visibility agree on null values."""
        from shared.policies.subscription import is_row_visible
        from src.models.contracts.policies import Expr, TablePolicies
        from src.models.contracts.tables import DocumentQuery

        doc_repo = DocumentRepository(db_session, test_table_with_data)
        await doc_repo.insert({"name": "Explicit Null", "amount": None}, created_by=None)
        await doc_repo.insert({"name": "Text Null", "amount": "null"}, created_by=None)
        expected = {"Acme Beta", "Explicit Null"} if is_null else {
            "Acme Corp", "Beta Inc", "Gamma LLC", "Delta Co", "Text Null",
        }
        where = {"amount": {"is_null": is_null}}

        documents, total = await doc_repo.query(DocumentQuery(where=where))
        assert {d.data["name"] for d in documents} == expected
        assert total == await doc_repo.count(where) == len(expected)
        groups = await doc_repo.count_by("name", where, extra_where=true())
        assert {group.value: group.count for group in groups} == dict.fromkeys(expected, 1)

        policies = TablePolicies.model_validate({
            "policies": [{"name": "allow_read", "actions": ["read"]}],
        })
        null_filter = {"is_null": {"row": "amount"}}
        subscription_filter = Expr.model_validate(null_filter if is_null else {"not": null_filter})
        all_documents, _ = await doc_repo.query(DocumentQuery())
        assert {
            d.data["name"] for d in all_documents
            if is_row_visible(d.data, policies, None, subscription_filter)
        } == expected

    @pytest.mark.asyncio
    async def test_combined_operators(self, db_session: AsyncSession, test_table_with_data):
        """Test combining multiple filter conditions."""
        doc_repo = DocumentRepository(db_session, test_table_with_data)

        from src.models.contracts.tables import DocumentQuery

        # Active status AND amount >= 150
        query = DocumentQuery(where={
            "status": "active",
            "amount": {"gte": "150"}
        })
        documents, total = await doc_repo.query(query)
        assert total == 1  # Only "Beta Inc" (active, 200)

    @pytest.mark.asyncio
    async def test_eq_operator_explicit(self, db_session: AsyncSession, test_table_with_data):
        """Test explicit eq operator (same as simple equality)."""
        doc_repo = DocumentRepository(db_session, test_table_with_data)

        from src.models.contracts.tables import DocumentQuery

        # Using explicit eq operator
        query = DocumentQuery(where={"status": {"eq": "active"}})
        documents, total = await doc_repo.query(query)
        assert total == 3

        # Should be same as simple equality
        query = DocumentQuery(where={"status": "active"})
        documents2, total2 = await doc_repo.query(query)
        assert total2 == 3

    @pytest.mark.asyncio
    async def test_simple_equality_boolean(self, db_session: AsyncSession, test_table_with_data):
        """Test simple equality filter with boolean values."""
        doc_repo = DocumentRepository(db_session, test_table_with_data)

        from src.models.contracts.tables import DocumentQuery

        query = DocumentQuery(where={"active": True})
        documents, total = await doc_repo.query(query)
        assert total == 3  # Acme Corp, Beta Inc, Delta Co
        assert all(d.data["active"] is True for d in documents)

        query = DocumentQuery(where={"active": False})
        documents, total = await doc_repo.query(query)
        assert total == 1  # Gamma LLC
        assert documents[0].data["name"] == "Gamma LLC"

    @pytest.mark.asyncio
    async def test_in_operator_boolean(self, db_session: AsyncSession, test_table_with_data):
        """Test in operator with boolean values (regression: str(True) -> 'True' != 'true')."""
        doc_repo = DocumentRepository(db_session, test_table_with_data)

        from src.models.contracts.tables import DocumentQuery

        query = DocumentQuery(where={"active": {"in": [True]}})
        documents, total = await doc_repo.query(query)
        assert total == 3  # Acme Corp, Beta Inc, Delta Co

        query = DocumentQuery(where={"active": {"in": [False]}})
        documents, total = await doc_repo.query(query)
        assert total == 1  # Gamma LLC

        query = DocumentQuery(where={"active": {"in": [True, False]}})
        documents, total = await doc_repo.query(query)
        assert total == 4  # All documents that have the active field

    @pytest.mark.asyncio
    async def test_ne_operator_boolean(self, db_session: AsyncSession, test_table_with_data):
        """Test ne operator with boolean values."""
        doc_repo = DocumentRepository(db_session, test_table_with_data)

        from src.models.contracts.tables import DocumentQuery

        query = DocumentQuery(where={"active": {"ne": True}})
        documents, total = await doc_repo.query(query)
        assert total == 2  # Gamma LLC (active=False) + Acme Beta (no active field)
        names = {d.data["name"] for d in documents}
        assert "Gamma LLC" in names

    @pytest.mark.asyncio
    async def test_in_operator_numeric(self, db_session: AsyncSession, test_table_with_data):
        """Test in operator with numeric values."""
        doc_repo = DocumentRepository(db_session, test_table_with_data)

        from src.models.contracts.tables import DocumentQuery

        query = DocumentQuery(where={"amount": {"in": [100, 200]}})
        documents, total = await doc_repo.query(query)
        assert total == 2  # Acme Corp (100) and Beta Inc (200)
        amounts = {d.data["amount"] for d in documents}
        assert amounts == {100, 200}


class TestILIKEEscaping:
    """Test that ILIKE wildcard characters in user input are properly escaped."""

    @pytest_asyncio.fixture
    async def test_table_with_wildcards(self, db_session: AsyncSession, test_org, test_user_email):
        """Create a test table with documents containing LIKE wildcard characters."""
        repo = TableRepository(db_session, test_org.id)

        from src.models.contracts.tables import TableCreate
        table_data = TableCreate(
            name=f"test_ilike_{uuid4().hex[:8]}",
        )
        table = await repo.create_table(table_data, created_by=test_user_email)

        doc_repo = DocumentRepository(db_session, table)

        await doc_repo.insert({"name": "100% Complete", "code": "A_B"}, created_by=test_user_email)
        await doc_repo.insert({"name": "50% Done", "code": "A_C"}, created_by=test_user_email)
        await doc_repo.insert({"name": "Normal Name", "code": "AXB"}, created_by=test_user_email)
        await doc_repo.insert({"name": "Another Normal", "code": "AXBC"}, created_by=test_user_email)

        return table

    @pytest.mark.asyncio
    async def test_contains_escapes_percent(self, db_session: AsyncSession, test_table_with_wildcards):
        """Test that % in contains search is treated as literal, not wildcard."""
        doc_repo = DocumentRepository(db_session, test_table_with_wildcards)

        from src.models.contracts.tables import DocumentQuery

        # Search for literal "%" — should only match documents with actual percent sign
        query = DocumentQuery(where={"name": {"contains": "%"}})
        documents, total = await doc_repo.query(query)
        assert total == 2  # "100% Complete" and "50% Done"
        assert all("%" in d.data["name"] for d in documents)

    @pytest.mark.asyncio
    async def test_contains_escapes_underscore(self, db_session: AsyncSession, test_table_with_wildcards):
        """Test that _ in contains search is treated as literal, not single-char wildcard."""
        doc_repo = DocumentRepository(db_session, test_table_with_wildcards)

        from src.models.contracts.tables import DocumentQuery

        # Search for literal "_" — should only match documents with actual underscore
        query = DocumentQuery(where={"code": {"contains": "_"}})
        documents, total = await doc_repo.query(query)
        assert total == 2  # "A_B" and "A_C"
        assert all("_" in d.data["code"] for d in documents)

    @pytest.mark.asyncio
    async def test_starts_with_escapes_wildcards(self, db_session: AsyncSession, test_table_with_wildcards):
        """Test that starts_with escapes wildcard characters."""
        doc_repo = DocumentRepository(db_session, test_table_with_wildcards)

        from src.models.contracts.tables import DocumentQuery

        # "A_B" as starts_with should NOT match "AXB" or "AXBC" (unescaped _ would match any char)
        query = DocumentQuery(where={"code": {"starts_with": "A_B"}})
        documents, total = await doc_repo.query(query)
        assert total == 1  # Only "A_B", not "AXB"
        assert documents[0].data["code"] == "A_B"

    @pytest.mark.asyncio
    async def test_ends_with_escapes_wildcards(self, db_session: AsyncSession, test_table_with_wildcards):
        """Test that ends_with escapes wildcard characters."""
        doc_repo = DocumentRepository(db_session, test_table_with_wildcards)

        from src.models.contracts.tables import DocumentQuery

        query = DocumentQuery(where={"name": {"ends_with": "% Complete"}})
        documents, total = await doc_repo.query(query)
        assert total == 1  # Only "100% Complete"
        assert documents[0].data["name"] == "100% Complete"


class TestSkipCount:
    """Test skip_count parameter for document queries."""

    @pytest_asyncio.fixture
    async def test_table_with_docs(self, db_session: AsyncSession, test_org, test_user_email):
        """Create a test table with some documents."""
        repo = TableRepository(db_session, test_org.id)

        from src.models.contracts.tables import TableCreate
        table_data = TableCreate(
            name=f"test_skipcount_{uuid4().hex[:8]}",
        )
        table = await repo.create_table(table_data, created_by=test_user_email)

        doc_repo = DocumentRepository(db_session, table)
        for i in range(5):
            await doc_repo.insert({"index": i}, created_by=test_user_email)

        return table

    @pytest.mark.asyncio
    async def test_skip_count_returns_negative_one(self, db_session: AsyncSession, test_table_with_docs):
        """Test that skip_count=True returns total=-1."""
        doc_repo = DocumentRepository(db_session, test_table_with_docs)

        from src.models.contracts.tables import DocumentQuery

        query = DocumentQuery(skip_count=True)
        documents, total = await doc_repo.query(query)
        assert total == -1
        assert len(documents) == 5

    @pytest.mark.asyncio
    async def test_skip_count_false_returns_real_count(self, db_session: AsyncSession, test_table_with_docs):
        """Test that skip_count=False (default) returns the real count."""
        doc_repo = DocumentRepository(db_session, test_table_with_docs)

        from src.models.contracts.tables import DocumentQuery

        query = DocumentQuery(skip_count=False)
        documents, total = await doc_repo.query(query)
        assert total == 5
        assert len(documents) == 5

    @pytest.mark.asyncio
    async def test_skip_count_default_is_false(self, db_session: AsyncSession, test_table_with_docs):
        """Test that the default is skip_count=False."""
        doc_repo = DocumentRepository(db_session, test_table_with_docs)

        from src.models.contracts.tables import DocumentQuery

        query = DocumentQuery()
        documents, total = await doc_repo.query(query)
        assert total == 5

    @pytest.mark.asyncio
    async def test_skip_count_with_pagination(self, db_session: AsyncSession, test_table_with_docs):
        """Test skip_count works correctly with pagination."""
        doc_repo = DocumentRepository(db_session, test_table_with_docs)

        from src.models.contracts.tables import DocumentQuery

        # First page with count
        query = DocumentQuery(limit=2, offset=0, skip_count=False)
        documents, total = await doc_repo.query(query)
        assert total == 5
        assert len(documents) == 2

        # Second page without count
        query = DocumentQuery(limit=2, offset=2, skip_count=True)
        documents, total = await doc_repo.query(query)
        assert total == -1
        assert len(documents) == 2


class TestTableCascadeDelete:
    """Test that deleting a table cascades to documents."""

    @pytest.mark.asyncio
    async def test_delete_table_deletes_documents(self, db_session: AsyncSession, test_org, test_user_email):
        """Test that deleting a table also deletes all its documents."""
        table_repo = TableRepository(db_session, test_org.id)

        from src.models.contracts.tables import TableCreate
        table_data = TableCreate(name=f"test_cascade_{uuid4().hex[:8]}")
        table = await table_repo.create_table(table_data, created_by=test_user_email)

        doc_repo = DocumentRepository(db_session, table)

        doc1 = await doc_repo.insert({"name": "Doc1"}, created_by=test_user_email)
        doc2 = await doc_repo.insert({"name": "Doc2"}, created_by=test_user_email)
        doc_ids = [doc1.id, doc2.id]

        success = await table_repo.delete_table(table.id)
        assert success is True

        stmt = select(Document).where(Document.id.in_(doc_ids))
        result = await db_session.execute(stmt)
        remaining = result.scalars().all()
        assert len(remaining) == 0


@pytest.mark.asyncio
async def test_numeric_ranges_and_order(db_session, test_org, test_user_email):
    from src.models.contracts.tables import DocumentQuery
    from src.models.contracts.tables import TableCreate
    table = await TableRepository(db_session, test_org.id).create_table(
        TableCreate(name=f"numeric_{uuid4().hex}"), created_by=test_user_email)
    repo = DocumentRepository(db_session, table)
    for value in [10_000_000, 9714, 831721, 1048576, -2, 1.5, "10000000", True, None, {}, []]:
        await repo.insert({"size": value}, created_by=test_user_email)
    await repo.insert({}, created_by=test_user_email)
    for op, expected in [("gte", [1048576, 10000000]), ("gt", [10000000]),
                         ("lt", [-2, 1.5, 9714, 831721]),
                         ("lte", [-2, 1.5, 9714, 831721, 1048576])]:
        docs, total = await repo.query(DocumentQuery(where={"size": {op: 1048576}}, order_by="size"))
        assert [d.data["size"] for d in docs] == expected
        assert total == len(expected)
    docs, _ = await repo.query(DocumentQuery(where={"size": {"gte": 0}}, order_by="size", order_dir="desc"))
    assert [d.data["size"] for d in docs] == [10000000, 1048576, 831721, 9714, 1.5]
    docs, _ = await repo.query(DocumentQuery(order_by="size"))
    assert [d.data["size"] for d in docs[:6]] == [-2, 1.5, 9714, 831721, 1048576, 10000000]


@pytest.mark.asyncio
async def test_reported_file_sizes(db_session, test_org, test_user_email):
    from src.models.contracts.tables import DocumentQuery, TableCreate
    table = await TableRepository(db_session, test_org.id).create_table(
        TableCreate(name=f"files_{uuid4().hex}"), created_by=test_user_email)
    repo = DocumentRepository(db_session, table)
    for size in [10000000, 9714, 831721]:
        await repo.insert({"size": size}, created_by=test_user_email)
    docs, _ = await repo.query(DocumentQuery(order_by="size", order_dir="desc"))
    assert [d.data["size"] for d in docs] == [10000000, 831721, 9714]


@pytest.mark.asyncio
async def test_string_timestamp_ranges(db_session, test_org, test_user_email):
    from src.models.contracts.tables import DocumentQuery, TableCreate
    table = await TableRepository(db_session, test_org.id).create_table(
        TableCreate(name=f"dates_{uuid4().hex}"), created_by=test_user_email)
    repo = DocumentRepository(db_session, table)
    for date in ["2026-01-01", "2026-02-01", "2026-03-01"]:
        await repo.insert({"date": date}, created_by=test_user_email)
    docs, _ = await repo.query(DocumentQuery(
        where={"date": {"gte": "2026-02-01", "lt": "2026-03-01"}}, order_by="date"))
    assert [d.data["date"] for d in docs] == ["2026-02-01"]


@pytest.mark.asyncio
async def test_string_equality_preserves_text_matches_after_repeated_counts(
    db_session, test_org, test_user_email, monkeypatch,
):
    from shared import table_documents
    from src.models.contracts.tables import DocumentQuery, TableCreate

    monkeypatch.setattr(table_documents, "_SLOW_COUNT_SECONDS", 0)
    table = await TableRepository(db_session, test_org.id).create_table(
        TableCreate(name=f"equality_{uuid4().hex}"), created_by=test_user_email,
    )
    repo = DocumentRepository(db_session, table)
    for value in [42, "42", True, "true", [1], "[1]", {"a": 1}, '{"a": 1}', None]:
        await repo.insert({"value": value}, created_by=test_user_email)
    await repo.insert({}, created_by=test_user_email)
    for needle in ["42", "true", "[1]", '{"a": 1}']:
        for predicate in [needle, {"eq": needle}]:
            where = {"value": predicate}
            assert await repo.count(where) == 2
            rows, total = await repo.query(DocumentQuery(where=where))
            assert total == len(rows) == 2
            assert sum(isinstance(row.data["value"], str) for row in rows) == 1
