"""Exercise the search route against a deliberately small PostgreSQL pool."""

import asyncio
import threading
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.core.auth import get_current_active_user, get_execution_context
from src.core.database import get_db
from src.models.orm.file_index import FileIndex
from src.routers import files
from src.services import source_search


@pytest.mark.asyncio
async def test_concurrent_regex_matching_leaves_pool_available(async_engine, monkeypatch):
    engine = create_async_engine(async_engine.url, pool_size=2, max_overflow=0, pool_timeout=0.5)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    path = f"capacity/{uuid4().hex}.py"
    async with sessions.begin() as db:
        db.add(FileIndex(path=path, content="value = 42"))

    async def database():
        async with sessions() as db:
            yield db

    async def authorize(db, *args):
        await db.scalar(select(1))  # Authentication has checked out a connection.

    app = FastAPI()
    app.include_router(files.router)
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_execution_context] = object
    app.dependency_overrides[get_current_active_user] = object
    monkeypatch.setattr(files, "authorize_operation", authorize)

    started = asyncio.Queue()
    release = asyncio.Event()
    candidates = source_search.iter_candidates

    async def pause_before_matching(*args, **kwargs):
        async for candidate in candidates(*args, **kwargs):
            started.put_nowait(True)
            await release.wait()
            yield candidate

    monkeypatch.setattr(source_search, "iter_candidates", pause_before_matching)
    body = dict(query=r"\d+", is_regex=True, output_mode="files", include_pattern=path)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            tasks = [asyncio.create_task(client.post("/api/files/search", json=body)) for _ in range(2)]
            try:
                for _ in tasks:
                    await asyncio.wait_for(started.get(), 5)
                async with sessions() as probe:
                    assert await probe.scalar(select(1)) == 1
                busy = await client.post("/api/files/search", json=body)
                assert busy.status_code == 429 and busy.headers["Retry-After"] == "1"
            finally:
                release.set()
                responses = await asyncio.gather(*tasks)
            assert [response.status_code for response in responses] == [200, 200]
    finally:
        async with sessions.begin() as db:
            await db.execute(delete(FileIndex).where(FileIndex.path == path))
        await engine.dispose()


@pytest.mark.asyncio
async def test_disconnect_stops_an_in_progress_file(db_session, monkeypatch):
    from src.models.contracts.editor import SearchRequest
    from src.services.source_search.candidates import Candidate
    from src.services.source_search.matching import Matcher

    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    scanned = []

    async def candidates(*args, **kwargs):
        yield Candidate(0, "", "sample.py", None, "first\nsecond")

    class SlowPattern:
        def finditer(self, line, *, timeout):
            scanned.append(line)
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
            return iter(())

    count = source_search.count_matches

    def observe_count(*args, **kwargs):
        try:
            return count(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(source_search, "count_matches", observe_count)
    monkeypatch.setattr(source_search, "iter_candidates", candidates)
    monkeypatch.setattr(source_search, "build_matcher", lambda *args: Matcher(SlowPattern()))
    try:
        with pytest.raises(source_search.SearchDisconnected):
            await source_search.run_search_request(
                db_session, SearchRequest(query="sample", output_mode="files"), started.wait,
            )
    finally:
        release.set()
    assert await asyncio.to_thread(finished.wait, 5)
    assert scanned == ["first"]


@pytest.mark.asyncio
async def test_page_deadline_cancels_the_scan_and_releases_capacity(db_session, monkeypatch):
    from src.models.contracts.editor import SearchRequest

    cancelled = asyncio.Event()

    async def blocked_scan(*args):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(source_search, "search_source", blocked_scan)
    monkeypatch.setattr(source_search, "SEARCH_TIMEOUT_SECONDS", 0)
    slots = asyncio.Semaphore(1)
    monkeypatch.setattr(source_search, "_SEARCH_SLOTS", slots)
    with pytest.raises(source_search.SearchDeadlineExceeded):
        await source_search.run_search_request(db_session, SearchRequest(query="sample"), asyncio.Event().wait)
    assert cancelled.is_set()
    assert not slots.locked()
