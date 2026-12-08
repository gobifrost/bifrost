"""Find agents that the current caller can run in Chat."""

import logging
import re
from contextlib import asynccontextmanager
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.log_safety import log_safe
from src.models.orm import Agent
from src.services.agent_write_policy import agent_query_in_reach
from src.services.authorization.callers import refresh_caller
from src.services.authorization.enforce import Caller
from src.services.authorization.agent_runtime import (
    AgentRuntimeAuthorizationError,
    authorize_agent_execution,
)

logger = logging.getLogger(__name__)


# Regex to match @[Agent Name] mentions (bracketed format).
# Length cap (1..256) prevents pathological backtracking on attacker-supplied
# chat messages that omit the closing bracket.
MENTION_PATTERN = re.compile(r"@\[([^\]]{1,256})\]")


class AgentRouter:

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        caller: Caller,
    ):
        self._session_factory = session_factory
        self._caller = caller

    @asynccontextmanager
    async def _db(self):
        """Short-lived DB session for discrete operations."""
        async with self._session_factory() as session:
            yield session
            await session.commit()

    async def parse_mention(
        self,
        message: str,
        available_agents: list[Agent] | None = None,
    ) -> Agent | None:
        """
        Parse @mention from user message and find matching agent.

        Args:
            message: User's message text

        Returns:
            Agent if a valid @mention was found, None otherwise
        """
        match = MENTION_PATTERN.search(message)
        if not match:
            return None

        agent_name = match.group(1).strip()

        if available_agents is None:
            available_agents = await self.get_available_agents()

        for agent in available_agents:
            if agent.name.lower() == agent_name.lower():
                logger.info(f"@mention routing to agent: {agent.name}")
                return agent

        logger.info("@mention did not match an accessible agent: %s", log_safe(agent_name))
        return None

    async def get_available_agents(self) -> list[Agent]:
        """Get active agents available to the current user for routing."""
        async with self._db() as session:
            caller = await refresh_caller(session, self._caller)
            candidates = (
                await session.execute(
                    agent_query_in_reach(caller).where(Agent.is_active.is_(True))
                )
            ).scalars().all()
            available: list[Agent] = []
            for candidate in candidates:
                try:
                    caller, agent = await authorize_agent_execution(
                        session, caller, candidate.id
                    )
                except AgentRuntimeAuthorizationError:
                    continue
                available.append(agent)
            self._caller = caller
            return available

    def strip_mention(self, message: str) -> str:
        """
        Remove @mention from message for cleaner processing.

        Args:
            message: Original message with @mention

        Returns:
            Message with @mention removed
        """
        return MENTION_PATTERN.sub("", message).strip()
