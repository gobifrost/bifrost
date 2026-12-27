"""
Unit tests for AI Usage Service.

Tests AI usage recording, pricing lookup, and caching functionality.
"""

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from src.services.model_catalog import parse_catalog
from src.services.ai_usage_service import (
    PRICING_KEY_PREFIX,
    backfill_model_costs,
    calculate_cost,
    get_cached_pricing,
    invalidate_pricing_cache,
    record_ai_usage,
)


USAGE_CATALOG = parse_catalog(
    {
        "anthropic": {
            "id": "anthropic",
            "name": "Anthropic",
            "npm": "@ai-sdk/anthropic",
            "models": {"claude-opus-4-5": {"id": "claude-opus-4-5", "name": "Claude Opus 4.5"}},
        }
    },
    fetched_at=None,
    source="bundled",
)


class TestCalculateCost:
    """Tests for calculate_cost function."""

    def test_calculates_cost_correctly(self):
        """Test basic cost calculation with known prices."""
        # GPT-4o pricing: $5/1M input, $15/1M output
        result = calculate_cost(
            input_tokens=1000,
            output_tokens=500,
            input_price_per_million=Decimal("5.00"),
            output_price_per_million=Decimal("15.00"),
        )

        # 1000/1M * $5 = $0.005
        # 500/1M * $15 = $0.0075
        # Total = $0.0125
        expected = Decimal("0.0125")
        assert result == expected

    def test_returns_none_when_no_pricing(self):
        """Test returns None when both prices are None."""
        result = calculate_cost(
            input_tokens=1000,
            output_tokens=500,
            input_price_per_million=None,
            output_price_per_million=None,
        )

        assert result is None

    def test_handles_partial_pricing_input_only(self):
        """Test handles case where only input pricing is set."""
        result = calculate_cost(
            input_tokens=1000,
            output_tokens=500,
            input_price_per_million=Decimal("5.00"),
            output_price_per_million=None,
        )

        expected = Decimal("0.005")
        assert result == expected

    def test_handles_partial_pricing_output_only(self):
        """Test handles case where only output pricing is set."""
        result = calculate_cost(
            input_tokens=1000,
            output_tokens=500,
            input_price_per_million=None,
            output_price_per_million=Decimal("15.00"),
        )

        expected = Decimal("0.0075")
        assert result == expected

    def test_zero_tokens_returns_zero_cost(self):
        """Test zero tokens results in zero cost."""
        result = calculate_cost(
            input_tokens=0,
            output_tokens=0,
            input_price_per_million=Decimal("5.00"),
            output_price_per_million=Decimal("15.00"),
        )

        assert result == Decimal("0")

    def test_large_token_counts(self):
        """Test handles large token counts correctly."""
        result = calculate_cost(
            input_tokens=1_000_000,
            output_tokens=1_000_000,
            input_price_per_million=Decimal("5.00"),
            output_price_per_million=Decimal("15.00"),
        )

        # 1M tokens at $5 = $5, 1M tokens at $15 = $15, total = $20
        expected = Decimal("20.00")
        assert result == expected

    def test_prices_cached_input_without_double_counting_it(self):
        """Provider input totals include cache reads, so split them from regular input."""
        result = calculate_cost(
            input_tokens=1_000,
            output_tokens=100,
            cache_read_tokens=800,
            input_price_per_million=Decimal("10"),
            output_price_per_million=Decimal("20"),
            cache_read_price_per_million=Decimal("1"),
        )

        # 200 uncached input at $10/M + 800 cache reads at $1/M +
        # 100 output at $20/M.
        assert result == Decimal("0.0048")

    def test_falls_back_to_regular_input_price_when_cache_rate_is_unknown(self):
        result = calculate_cost(
            input_tokens=1_000,
            output_tokens=0,
            cache_read_tokens=800,
            input_price_per_million=Decimal("10"),
            output_price_per_million=Decimal("20"),
        )

        assert result == Decimal("0.010")


class TestGetCachedPricing:
    """Tests for get_cached_pricing function."""

    @pytest.fixture
    def mock_redis(self):
        """Create mock Redis client."""
        return AsyncMock()

    @pytest.fixture
    def mock_session(self):
        """Create mock database session."""
        return AsyncMock()

    @pytest.mark.asyncio
    async def test_returns_cached_price(self, mock_redis, mock_session):
        """Test returns price from Redis cache."""
        mock_redis.get.return_value = json.dumps({
            "input_price": "5.00",
            "output_price": "15.00",
            "cache_read_price": "0.50",
        })

        pricing = await get_cached_pricing(
            mock_redis, mock_session, "openai", "gpt-4o"
        )

        assert pricing == (Decimal("5.00"), Decimal("15.00"), Decimal("0.50"), None)
        mock_redis.get.assert_called_once_with(f"{PRICING_KEY_PREFIX}openai:gpt-4o")
        mock_session.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_falls_back_to_db_on_cache_miss(self, mock_redis, mock_session):
        """Test falls back to database when cache misses."""
        mock_redis.get.return_value = None

        # Mock DB result
        mock_pricing = MagicMock()
        mock_pricing.input_price_per_million = Decimal("5.00")
        mock_pricing.output_price_per_million = Decimal("15.00")
        mock_pricing.cache_read_price_per_million = Decimal("0.50")
        mock_pricing.cache_write_price_per_million = None

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_pricing
        mock_session.execute.return_value = mock_result

        pricing = await get_cached_pricing(
            mock_redis, mock_session, "openai", "gpt-4o"
        )

        assert pricing == (Decimal("5.00"), Decimal("15.00"), Decimal("0.50"), None)
        mock_session.execute.assert_called_once()
        # Should cache the result
        mock_redis.setex.assert_called_once()

    @pytest.mark.asyncio
    async def test_caches_not_found_result(self, mock_redis, mock_session):
        """Test caches 'not found' result to avoid repeated DB lookups."""
        mock_redis.get.return_value = None

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        pricing = await get_cached_pricing(
            mock_redis, mock_session, "openai", "gpt-4o"
        )

        assert pricing == (None, None, None, None)
        # Should still cache the "not found" result
        mock_redis.setex.assert_called_once()
        cached_data = json.loads(mock_redis.setex.call_args[0][2])
        assert cached_data["input_price"] is None
        assert cached_data["output_price"] is None

    @pytest.mark.asyncio
    async def test_handles_redis_error_gracefully(self, mock_redis, mock_session):
        """Test handles Redis errors and falls back to DB."""
        mock_redis.get.side_effect = Exception("Redis connection error")

        mock_pricing = MagicMock()
        mock_pricing.input_price_per_million = Decimal("5.00")
        mock_pricing.output_price_per_million = Decimal("15.00")
        mock_pricing.cache_read_price_per_million = Decimal("0.50")
        mock_pricing.cache_write_price_per_million = None

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_pricing
        mock_session.execute.return_value = mock_result

        pricing = await get_cached_pricing(
            mock_redis, mock_session, "openai", "gpt-4o"
        )

        # Should still work via DB
        assert pricing == (Decimal("5.00"), Decimal("15.00"), Decimal("0.50"), None)


    @pytest.mark.asyncio
    async def test_a_database_error_reaches_the_caller(self, mock_redis, mock_session):
        """The caller's transaction is gone, so the error is the caller's."""
        mock_redis.get.return_value = None
        disconnect = DBAPIError("SELECT", None, Exception("closed"), connection_invalidated=True)
        mock_session.execute.side_effect = disconnect

        with pytest.raises(DBAPIError) as raised:
            await get_cached_pricing(mock_redis, mock_session, "openai", "gpt-4o")

        assert raised.value is disconnect


class TestInvalidatePricingCache:
    """Tests for invalidate_pricing_cache function."""

    @pytest.fixture
    def mock_redis(self):
        """Create mock Redis client."""
        return AsyncMock()

    @pytest.mark.asyncio
    async def test_deletes_pricing_cache(self, mock_redis):
        """Test deletes pricing cache for model."""
        await invalidate_pricing_cache(mock_redis, "openai", "gpt-4o")

        mock_redis.delete.assert_called_once_with(f"{PRICING_KEY_PREFIX}openai:gpt-4o")


class TestRecordAIUsage:
    """Tests for record_ai_usage function."""

    @pytest.fixture(autouse=True)
    def catalog(self):
        """A small catalog in place of the stored one (the session is a mock)."""
        with (
            patch("src.services.model_pricing.get_model_catalog", new=AsyncMock(return_value=USAGE_CATALOG)),
        ):
            yield USAGE_CATALOG

    @pytest.fixture
    def mock_redis(self):
        """Create mock Redis client."""
        redis = AsyncMock()
        redis.exists.return_value = False
        return redis

    @pytest.fixture
    def mock_session(self):
        """Create mock database session."""
        session = AsyncMock()
        session.add = MagicMock()
        return session

    @pytest.mark.asyncio
    async def test_records_usage_with_pricing(self, mock_redis, mock_session):
        """Test records AI usage when pricing is available."""
        execution_id = uuid4()

        # Mock pricing lookup
        mock_redis.get.return_value = json.dumps({
            "input_price": "5.00",
            "output_price": "15.00",
        })

        # Patch at the ORM model module level where AIUsage is defined
        with patch("src.models.orm.ai_usage.AIUsage") as MockAIUsage:
            mock_usage = MagicMock()
            MockAIUsage.return_value = mock_usage

            await record_ai_usage(
                session=mock_session,
                redis_client=mock_redis,
                provider="openai",
                model="gpt-4o",
                input_tokens=1000,
                output_tokens=500,
                duration_ms=150,
                execution_id=execution_id,
            )

            # Should have created AIUsage with cost
            MockAIUsage.assert_called_once()
            call_kwargs = MockAIUsage.call_args[1]
            assert call_kwargs["provider"] == "openai"
            assert call_kwargs["model"] == "gpt-4o"
            assert call_kwargs["input_tokens"] == 1000
            assert call_kwargs["output_tokens"] == 500
            assert call_kwargs["cost"] is not None

            mock_session.add.assert_called_once_with(mock_usage)
            mock_session.flush.assert_called_once()

    @pytest.mark.asyncio
    async def test_exact_cost_wins_while_catalog_fills_missing_price(
        self, mock_redis, mock_session
    ):
        """Exact response cost wins while the catalog fills future pricing."""
        exact_cost = Decimal("0.00012345")
        filled_pricing = (
            Decimal("0.20"),
            Decimal("0.80"),
            Decimal("0.02"),
            None,
        )

        with (
            patch("src.models.orm.ai_usage.AIUsage") as MockAIUsage,
            patch(
                "src.services.ai_usage_service.get_cached_pricing",
                new=AsyncMock(
                    side_effect=[
                        (None, None, None, None),
                        filled_pricing,
                    ]
                ),
            ) as pricing_lookup,
            patch(
                "src.services.model_pricing.fill_pricing_from_catalog",
                new=AsyncMock(return_value=True),
            ) as fill,
        ):
            await record_ai_usage(
                session=mock_session,
                redis_client=mock_redis,
                provider="openrouter",
                model="deepseek/deepseek-v4-flash",
                input_tokens=10_000,
                output_tokens=500,
                cache_read_tokens=8_000,
                provider_cost=exact_cost,
                execution_id=uuid4(),
            )

        fill.assert_awaited_once_with(
            mock_session,
            provider="openrouter",
            model="deepseek/deepseek-v4-flash",
            usage_name="deepseek/deepseek-v4-flash",
        )
        assert pricing_lookup.await_count == 2
        call_kwargs = MockAIUsage.call_args.kwargs
        assert call_kwargs["provider"] == "openrouter"
        assert call_kwargs["model"] == "deepseek/deepseek-v4-flash"
        assert call_kwargs["cache_read_tokens"] == 8_000
        assert call_kwargs["provider_cost"] == exact_cost
        assert call_kwargs["cost"] == exact_cost

    @pytest.mark.asyncio
    async def test_stores_undated_model_id_for_native_providers(self, mock_redis, mock_session):
        """A dated snapshot shares its predecessor's usage rows and price."""
        mock_redis.get.return_value = json.dumps({
            "input_price": "3.00",
            "output_price": "15.00",
        })

        with patch("src.models.orm.ai_usage.AIUsage") as MockAIUsage:
            await record_ai_usage(
                session=mock_session,
                redis_client=mock_redis,
                provider="anthropic",
                model="claude-opus-4-5-20251101",
                input_tokens=2000,
                output_tokens=1000,
                execution_id=uuid4(),
            )

        assert MockAIUsage.call_args[1]["model"] == "claude-opus-4-5"

    @pytest.mark.asyncio
    async def test_records_usage_without_pricing(self, mock_redis, mock_session):
        """Test records AI usage with null cost when pricing unavailable."""
        execution_id = uuid4()

        # Mock no pricing in cache or DB
        mock_redis.get.return_value = json.dumps({
            "input_price": None,
            "output_price": None,
        })

        with patch("src.models.orm.ai_usage.AIUsage") as MockAIUsage:
            mock_usage = MagicMock()
            MockAIUsage.return_value = mock_usage

            await record_ai_usage(
                session=mock_session,
                redis_client=mock_redis,
                provider="openai",
                model="unknown-model",
                input_tokens=1000,
                output_tokens=500,
                execution_id=execution_id,
            )

            call_kwargs = MockAIUsage.call_args[1]
            assert call_kwargs["cost"] is None

    @pytest.mark.asyncio
    async def test_handles_errors_gracefully(self, mock_redis, mock_session):
        """Test handles errors without raising."""
        mock_redis.get.return_value = json.dumps({
            "input_price": "5.00",
            "output_price": "15.00",
        })
        mock_session.flush.side_effect = Exception("DB error")

        # Should not raise
        with patch("src.models.orm.ai_usage.AIUsage"):

            await record_ai_usage(
                session=mock_session,
                redis_client=mock_redis,
                provider="openai",
                model="gpt-4o",
                input_tokens=1000,
                output_tokens=500,
            )


    @pytest.mark.asyncio
    async def test_a_database_error_reaches_the_caller(self, mock_redis, mock_session):
        """Swallowing it would leave the caller committing a dead transaction."""
        mock_redis.get.return_value = json.dumps({
            "input_price": "5.00",
            "output_price": "15.00",
        })
        disconnect = DBAPIError("INSERT", None, Exception("closed"), connection_invalidated=True)
        mock_session.flush.side_effect = disconnect

        with patch("src.models.orm.ai_usage.AIUsage"):
            with pytest.raises(DBAPIError) as raised:
                await record_ai_usage(
                    session=mock_session,
                    redis_client=mock_redis,
                    provider="openai",
                    model="gpt-4o",
                    input_tokens=1000,
                    output_tokens=500,
                )

        assert raised.value is disconnect


class TestBackfillModelCosts:
    """Tests for backfill_model_costs function."""

    @pytest.fixture
    def mock_redis(self):
        """Create mock Redis client."""
        return AsyncMock()

    @pytest.fixture
    def mock_session(self):
        """Create mock database session."""
        session = AsyncMock()
        return session

    @pytest.mark.asyncio
    async def test_updates_records_with_null_cost(self, mock_redis, mock_session):
        """Test updates records that have NULL cost."""
        # Mock update result with 5 rows updated
        mock_result = MagicMock()
        mock_result.rowcount = 5
        mock_session.execute.return_value = mock_result

        count = await backfill_model_costs(
            session=mock_session,
            redis_client=mock_redis,
            provider="openai",
            model="gpt-4o",
            input_price_per_million=Decimal("5.00"),
            output_price_per_million=Decimal("15.00"),
        )

        assert count == 5
        mock_session.execute.assert_called_once()
        mock_session.flush.assert_called_once()

    @pytest.mark.asyncio
    async def test_returns_zero_when_no_records_to_update(self, mock_redis, mock_session):
        """Test returns 0 when no records have NULL cost."""
        mock_result = MagicMock()
        mock_result.rowcount = 0
        mock_session.execute.return_value = mock_result

        count = await backfill_model_costs(
            session=mock_session,
            redis_client=mock_redis,
            provider="openai",
            model="gpt-4o",
            input_price_per_million=Decimal("5.00"),
            output_price_per_million=Decimal("15.00"),
        )

        assert count == 0

    @pytest.mark.asyncio
    async def test_raises_on_db_error(self, mock_redis, mock_session):
        """Test raises exception on database error."""
        mock_session.execute.side_effect = Exception("DB connection error")

        with pytest.raises(Exception, match="DB connection error"):
            await backfill_model_costs(
                session=mock_session,
                redis_client=mock_redis,
                provider="openai",
                model="gpt-4o",
                input_price_per_million=Decimal("5.00"),
                output_price_per_million=Decimal("15.00"),
            )
