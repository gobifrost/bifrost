"""
Unit tests for AI Usage Service — agent_run_id paths.

Tests that record_ai_usage stores the agent_run_id parameter.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.services.model_catalog import parse_catalog
from src.services.ai_usage_service import record_ai_usage


class TestRecordAIUsageWithAgentRunId:
    """Tests for record_ai_usage with agent_run_id."""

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
    async def test_record_ai_usage_with_agent_run_id(self, mock_redis, mock_session):
        """Verify AIUsage object is created with correct agent_run_id."""
        agent_run_id = uuid4()

        mock_redis.get.return_value = json.dumps({
            "input_price": "3.00",
            "output_price": "15.00",
        })

        empty_catalog = AsyncMock(
            return_value=parse_catalog({}, fetched_at=None, source="bundled")
        )
        with patch("src.models.orm.ai_usage.AIUsage") as MockAIUsage, \
             patch("src.services.model_pricing.get_model_catalog", new=empty_catalog):
            mock_usage = MagicMock()
            MockAIUsage.return_value = mock_usage

            await record_ai_usage(
                session=mock_session,
                redis_client=mock_redis,
                provider="anthropic",
                model="claude-sonnet-4-20250514",
                input_tokens=2000,
                output_tokens=800,
                reasoning_tokens=300,
                duration_ms=320,
                agent_run_id=agent_run_id,
            )

            # Verify AIUsage was created with agent_run_id
            MockAIUsage.assert_called_once()
            call_kwargs = MockAIUsage.call_args[1]
            assert call_kwargs["agent_run_id"] == agent_run_id
            assert call_kwargs["provider"] == "anthropic"
            # Native providers store the id without its date suffix.
            assert call_kwargs["model"] == "claude-sonnet-4"
            assert call_kwargs["input_tokens"] == 2000
            assert call_kwargs["reasoning_tokens"] == 300
            assert call_kwargs["output_tokens"] == 800
            assert call_kwargs["cost"] is not None

            # Verify DB operations
            mock_session.add.assert_called_once_with(mock_usage)
            mock_session.flush.assert_called_once()
