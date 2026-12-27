"""Tests for worker loading code from S3 via Redis cache."""

import json

from unittest.mock import MagicMock, patch


class TestGetModuleSyncFromCache:
    """Test get_module_sync returns cached modules from Redis."""

    def test_worker_loads_code_from_redis_cache(self):
        """Worker should load workflow code from Redis cache using path."""
        from src.core.module_cache_sync import get_module_sync

        with patch(
            "src.core.module_cache_sync._get_sync_redis"
        ) as mock_redis_factory:
            cached = json.dumps(
                {
                    "content": "from bifrost import workflow\n@workflow\ndef test(): return {}",
                    "path": "workflows/test.py",
                    "hash": "abc123",
                }
            )
            mock_redis = MagicMock()
            mock_redis.get.return_value = cached
            mock_redis_factory.return_value = mock_redis

            result = get_module_sync("workflows/test.py")
            assert result is not None
            assert result["content"] == "from bifrost import workflow\n@workflow\ndef test(): return {}"
            assert result["path"] == "workflows/test.py"
            assert result["hash"] == "abc123"

    def test_cache_miss_returns_none(self):
        """When both Redis and S3 miss, should return None."""
        from src.core.module_cache_sync import get_module_sync

        with (
            patch(
                "src.core.module_cache_sync._get_sync_redis"
            ) as mock_redis_factory,
            patch("src.core.module_cache_sync._get_storage_module") as mock_s3,
        ):
            mock_redis = MagicMock()
            mock_redis.get.return_value = None
            mock_redis_factory.return_value = mock_redis
            mock_s3.return_value = None

            result = get_module_sync("workflows/nonexistent.py")
            assert result is None

    def test_s3_fallback_on_redis_miss(self):
        """When Redis misses but S3 has the module, should return it and re-cache."""
        from src.core.module_cache_sync import get_module_sync

        code_content = "from bifrost import workflow\n@workflow\ndef run(): pass"
        code_bytes = code_content.encode("utf-8")

        with (
            patch(
                "src.core.module_cache_sync._get_sync_redis"
            ) as mock_redis_factory,
            patch("src.core.module_cache_sync._get_storage_module") as mock_s3,
        ):
            mock_redis = MagicMock()
            mock_redis.get.return_value = None  # Redis miss
            mock_redis_factory.return_value = mock_redis
            mock_s3.return_value = code_bytes  # S3 hit

            result = get_module_sync("workflows/s3_test.py")
            assert result is not None
            assert result["content"] == code_content
            assert result["path"] == "workflows/s3_test.py"
            # Verify it was cached back to Redis
            mock_redis.setex.assert_called_once()
