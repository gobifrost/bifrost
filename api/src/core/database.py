"""
Database Configuration and Session Management

Provides async SQLAlchemy engine and session factory for PostgreSQL.
Uses async connection pooling for optimal performance.
"""

import ssl
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from sqlalchemy import event
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from src.config import Settings, get_settings


def _prepare_asyncpg_url(
    url: str,
    *,
    application_name: str = "bifrost",
) -> tuple[str, dict]:
    """
    Prepare a database URL for asyncpg compatibility.

    asyncpg doesn't accept 'sslmode' as a URL query parameter - it requires
    SSL to be configured via connect_args instead. This function extracts
    sslmode from the URL and converts it to the appropriate SSL context.

    connect_args also carry ``application_name``, which PgBouncer accepts as a
    startup parameter. Server timeouts are not startup parameters; they are
    applied per transaction by ``install_session_timeouts``.

    Args:
        url: PostgreSQL database URL (may contain sslmode parameter)
        application_name: Reported name, unless the DSN already sets one

    Returns:
        Tuple of (cleaned_url without sslmode, connect_args dict with ssl and
        allowed session settings)

    Example:
        URL with ?sslmode=require -> (URL without param, {"ssl": SSLContext})
    """
    parsed = urlparse(url)
    query_params = parse_qs(parsed.query)
    connect_args: dict = {}

    # Extract and convert sslmode to asyncpg's ssl parameter
    if "sslmode" in query_params:
        sslmode = query_params.pop("sslmode")[0]

        if sslmode in ("require", "verify-ca", "verify-full"):
            # Bifrost strengthens every encrypted mode to authenticated TLS.
            # Encryption without certificate and hostname verification still
            # permits an active network attacker to impersonate PostgreSQL.
            # PROTOCOL_TLS_CLIENT requires certificate validation and hostname
            # checks; the assertions in test_database_tls.py lock this down.
            ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # NOSONAR
            ssl_context.load_default_certs()
            connect_args["ssl"] = ssl_context
        elif sslmode == "prefer":
            # Try SSL but don't require it
            connect_args["ssl"] = "prefer"
        # "disable" and "allow" don't need ssl parameter

    # PgBouncer in transaction mode rejects startup parameters it does not
    # allowlist ("unsupported startup parameter"), which kills the connection.
    # application_name is allowlisted; timeouts are not, so they are applied
    # per transaction instead. A DSN-specified application_name wins: asyncpg
    # applies server_settings after the DSN, so copying it here would silently
    # overwrite the operator's value.
    if "application_name" not in query_params:
        connect_args["server_settings"] = {"application_name": application_name}

    # Rebuild URL without sslmode
    new_query = urlencode(query_params, doseq=True)
    cleaned_url = urlunparse(parsed._replace(query=new_query))

    return cleaned_url, connect_args


def install_session_timeouts(
    engine: AsyncEngine,
    *,
    idle_in_transaction_session_timeout_ms: int | None,
    statement_timeout_ms: int | None,
) -> None:
    """Apply the session timeouts to every transaction this engine starts.

    PgBouncer in transaction mode only accepts allowlisted startup
    parameters, so this cannot ride in ``connect_args``. ``SET LOCAL`` is
    transaction scoped: it resets at COMMIT or ROLLBACK, so the setting never
    leaks onto the server connection a later client is handed. ``0`` disables
    either timeout, as the server settings themselves do. An unset value leaves
    the database policy intact; with neither override, no listener is installed.
    """

    if idle_in_transaction_session_timeout_ms is None and statement_timeout_ms is None:
        return

    def begin(conn: Connection) -> None:
        if idle_in_transaction_session_timeout_ms is not None:
            conn.exec_driver_sql(
                "SET LOCAL idle_in_transaction_session_timeout = "
                f"{int(idle_in_transaction_session_timeout_ms)}"
            )
        if statement_timeout_ms is not None:
            conn.exec_driver_sql(
                f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}"
            )

    event.listen(engine.sync_engine, "begin", begin)


def create_pool_engine(
    url: str,
    *,
    pool_size: int,
    max_overflow: int,
    pool_timeout: int,
    echo: bool = False,
    application_name: str = "bifrost",
    idle_in_transaction_session_timeout_ms: int | None = None,
    statement_timeout_ms: int | None = None,
) -> AsyncEngine:
    """An engine for one of the process's connection pools.

    There is no pre-ping. After a database or pooler restart, the first
    statement on a broken connection fails and SQLAlchemy invalidates the
    pool, so later checkouts reconnect. Connections already checked out when
    that happens are not repaired: each can still fail once, and every engine
    in every process detects the restart on its own. Pre-ping instead spent a
    round trip and a rollback on every checkout to hide those failures.

    This assumes the pooler does not close idle client connections on its
    own (PgBouncer ``client_idle_timeout``, disabled by default). A timeout
    shorter than ``pool_recycle`` would fail the first statement on every
    connection that sat idle that long.
    """
    db_url, connect_args = _prepare_asyncpg_url(
        url,
        application_name=application_name,
    )
    engine = create_async_engine(
        db_url,
        echo=echo,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_pre_ping=False,
        pool_timeout=pool_timeout,
        pool_recycle=1800,  # Recycle connections every 30 min
        connect_args=connect_args,
    )
    install_session_timeouts(
        engine,
        idle_in_transaction_session_timeout_ms=idle_in_transaction_session_timeout_ms,
        statement_timeout_ms=statement_timeout_ms,
    )
    return engine


# Global engine and session factory (initialized on startup)
_engine: AsyncEngine | None = None
_async_session_factory: async_sessionmaker[AsyncSession] | None = None
# Work acceptance runs while a request usually still holds a connection from
# the main pool. Its own small pool means a burst of requests can never wait
# on each other for a second connection.
_dispatch_engine: AsyncEngine | None = None
_dispatch_session_factory: async_sessionmaker[AsyncSession] | None = None
# An executor's heartbeat has its own connection: a heartbeat that waited
# behind the runs' queries could make a busy, healthy executor look lost.
_liveness_engine: AsyncEngine | None = None
_liveness_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine(settings: Settings | None = None) -> AsyncEngine:
    """
    Get or create the async SQLAlchemy engine.

    Args:
        settings: Optional settings override (for testing)

    Returns:
        AsyncEngine instance
    """
    global _engine

    if _engine is None:
        if settings is None:
            settings = get_settings()

        pool_size = settings.database_pool_size
        max_overflow = settings.database_max_overflow
        # Retain the existing bounded connection allowance after a burst.
        # QueuePool discards returned overflow connections, which otherwise
        # repeats connection setup on this process's main request/claim path.
        # Preserve SQLAlchemy's unlimited sentinels (size 0, overflow -1).
        if pool_size > 0 and max_overflow >= 0:
            pool_size, max_overflow = pool_size + max_overflow, 0

        _engine = create_pool_engine(
            settings.database_url,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_timeout=30,  # Fail fast when pool is exhausted
            echo=settings.debug,
            application_name=settings.database_application_name,
            idle_in_transaction_session_timeout_ms=settings.database_idle_in_transaction_timeout_ms,
            statement_timeout_ms=settings.database_statement_timeout_ms,
        )

    return _engine


def get_session_factory(settings: Settings | None = None) -> async_sessionmaker[AsyncSession]:
    """
    Get or create the async session factory.

    Args:
        settings: Optional settings override (for testing)

    Returns:
        async_sessionmaker instance
    """
    global _async_session_factory

    if _async_session_factory is None:
        engine = get_engine(settings)
        _async_session_factory = async_sessionmaker(
            engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        # Defense-in-depth: reject any flush that would mutate/delete a
        # solution-managed entity outside the deploy path (criterion 6).
        from src.services.solutions.guard import install_solution_write_guard
        install_solution_write_guard()

    return _async_session_factory


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    Dependency for getting database sessions in FastAPI routes.

    Yields:
        AsyncSession that is automatically closed after request

    Usage:
        @router.get("/items")
        async def get_items(db: AsyncSession = Depends(get_db, scope="function")):
            ...
    """
    session_factory = get_session_factory()
    async with session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_optional_db() -> AsyncGenerator[AsyncSession | None, None]:
    """
    Dependency for optional database sessions.

    Use for endpoints that may not always need the database.

    Yields:
        AsyncSession or None
    """
    session_factory = get_session_factory()
    async with session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def get_db_context() -> AsyncGenerator[AsyncSession, None]:
    """
    Context manager for getting database sessions outside of FastAPI routes.

    Useful for background tasks, CLI commands, and tests.

    Usage:
        async with get_db_context() as db:
            result = await db.execute(select(User))
    """
    session_factory = get_session_factory()
    async with session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def _get_dispatch_session_factory() -> async_sessionmaker[AsyncSession]:
    global _dispatch_engine, _dispatch_session_factory

    if _dispatch_session_factory is None:
        settings = get_settings()
        _dispatch_engine = create_pool_engine(
            settings.database_url,
            pool_size=settings.database_dispatch_pool_size,
            max_overflow=settings.database_dispatch_max_overflow,
            pool_timeout=30,
            echo=settings.debug,
            application_name=settings.database_application_name,
            idle_in_transaction_session_timeout_ms=settings.database_idle_in_transaction_timeout_ms,
            statement_timeout_ms=settings.database_statement_timeout_ms,
        )
        _dispatch_session_factory = async_sessionmaker(
            _dispatch_engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return _dispatch_session_factory


@asynccontextmanager
async def get_dispatch_db_context() -> AsyncGenerator[AsyncSession, None]:
    """Session for accepting work from inside a request (separate pool)."""
    async with _get_dispatch_session_factory()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def _get_liveness_session_factory() -> async_sessionmaker[AsyncSession]:
    global _liveness_engine, _liveness_session_factory

    if _liveness_session_factory is None:
        settings = get_settings()
        _liveness_engine = create_pool_engine(
            settings.database_url,
            pool_size=1,
            max_overflow=0,
            pool_timeout=10,
            echo=settings.debug,
            application_name=settings.database_application_name,
            idle_in_transaction_session_timeout_ms=settings.database_idle_in_transaction_timeout_ms,
            statement_timeout_ms=settings.database_statement_timeout_ms,
        )
        _liveness_session_factory = async_sessionmaker(
            _liveness_engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return _liveness_session_factory


@asynccontextmanager
async def get_liveness_db_context() -> AsyncGenerator[AsyncSession, None]:
    """Session for an executor's heartbeat (its own single connection)."""
    async with _get_liveness_session_factory()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def init_db() -> None:
    """
    Initialize database connection and verify connectivity.

    Called on application startup.
    """
    engine = get_engine()

    # Test connection
    async with engine.begin() as conn:
        await conn.run_sync(lambda _: None)


async def close_db() -> None:
    """
    Close database connections.

    Called on application shutdown.
    """
    global _engine, _async_session_factory, _dispatch_engine, _dispatch_session_factory
    global _liveness_engine, _liveness_session_factory

    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _async_session_factory = None
    if _dispatch_engine is not None:
        await _dispatch_engine.dispose()
        _dispatch_engine = None
        _dispatch_session_factory = None
    if _liveness_engine is not None:
        await _liveness_engine.dispose()
        _liveness_engine = None
        _liveness_session_factory = None


def reset_db_state() -> None:
    """
    Reset database state (for testing).

    Clears the engine and session factory so they are recreated
    with fresh settings on next access.
    """
    global _engine, _async_session_factory, _dispatch_engine, _dispatch_session_factory
    global _liveness_engine, _liveness_session_factory
    _engine = None
    _async_session_factory = None
    _dispatch_engine = None
    _dispatch_session_factory = None
    _liveness_engine = None
    _liveness_session_factory = None
