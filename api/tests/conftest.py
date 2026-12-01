import asyncio
import os
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest

from desk.db import connect
from desk.migrate import migrate

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

BASE_DSN = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres@localhost:5432/postgres")


def _with_db(dsn: str, name: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit(parts._replace(path=f"/{name}"))


@pytest.fixture(scope="session")
def fresh_db_dsn() -> object:
    created: list[str] = []

    def make() -> str:
        name = f"desk_test_{uuid.uuid4().hex[:10]}"
        with psycopg.connect(BASE_DSN, autocommit=True) as conn:
            conn.execute(f'create database "{name}"')
        created.append(name)
        return _with_db(BASE_DSN, name)

    yield make
    with psycopg.connect(BASE_DSN, autocommit=True) as conn:
        for name in created:
            conn.execute(f'drop database if exists "{name}" with (force)')


@pytest.fixture(scope="session")
async def db_dsn(fresh_db_dsn: object) -> str:
    dsn = fresh_db_dsn()
    await migrate(dsn)
    return dsn


@pytest.fixture
async def db(db_dsn: str) -> AsyncIterator[psycopg.AsyncConnection]:
    async with connect(db_dsn) as conn:
        yield conn
        await conn.rollback()


@pytest.fixture
def llm_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from desk import settings
    from desk.agents import llm

    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-key-123456")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test-key-123456")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-test-key-123456")
    settings.get.cache_clear()
    llm._limiters.clear()
    llm._clients.clear()
    yield
    settings.get.cache_clear()


@pytest.fixture
async def own_dsn(fresh_db_dsn: object) -> str:
    dsn = fresh_db_dsn()
    await migrate(dsn)
    return dsn


@pytest.fixture
async def own_db(own_dsn: str) -> AsyncIterator[psycopg.AsyncConnection]:
    async with connect(own_dsn) as conn:
        yield conn
