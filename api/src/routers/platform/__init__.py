"""
Platform Admin Routers

Provides API endpoints for platform administration including:
- Process pool management and monitoring
- Queue status
"""

from src.routers.platform.workers import (
    queue_router,
    router as workers_router,
)

__all__ = [
    "workers_router",
    "queue_router",
]
