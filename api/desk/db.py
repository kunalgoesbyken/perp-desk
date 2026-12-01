from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


async def _session_defaults(conn: AsyncConnection) -> None:
    await conn.execute("set timezone = 'UTC'")
    await conn.commit()


def pool(dsn: str, *, min_size: int = 1, max_size: int = 5) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        dsn,
        min_size=min_size,
        max_size=max_size,
        kwargs={"row_factory": dict_row, "autocommit": False},
        configure=_session_defaults,
        open=False,
    )


@asynccontextmanager
async def connect(dsn: str, *, autocommit: bool = False) -> AsyncIterator[AsyncConnection]:
    conn = await AsyncConnection.connect(dsn, row_factory=dict_row)
    try:
        await _session_defaults(conn)
        await conn.set_autocommit(autocommit)
        yield conn
    finally:
        await conn.close()


@asynccontextmanager
async def held_lock(conn: AsyncConnection, name: str) -> AsyncIterator[None]:
    await conn.execute("select pg_advisory_lock(hashtext(%s))", (name,))
    try:
        yield
    finally:
        await conn.execute("select pg_advisory_unlock(hashtext(%s))", (name,))


async def advisory_lock(conn: AsyncConnection, name: str) -> bool:
    row = await (await conn.execute("select pg_try_advisory_lock(hashtext(%s)) as ok", (name,))).fetchone()
    return bool(row["ok"])


async def advisory_unlock(conn: AsyncConnection, name: str) -> None:
    await conn.execute("select pg_advisory_unlock(hashtext(%s))", (name,))
    await conn.commit()
