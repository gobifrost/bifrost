"""
Purpose-specific path constants.

Each service that needs local filesystem access gets its own dedicated path.
This avoids coupling between services and makes dependencies explicit.

Python modules are loaded from Redis via virtual imports, NOT from filesystem.
"""

from pathlib import Path

# =============================================================================
# Purpose-Specific Paths
# =============================================================================
# Each service gets its own directory. These are created on-demand by the
# services that use them, not pre-created.

# Temp files during workflow execution (SDK file operations)
TEMP_PATH = Path("/tmp/bifrost/temp")

# Files uploaded via form file fields
UPLOADS_PATH = Path("/tmp/bifrost/uploads")
