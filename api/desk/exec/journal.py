from datetime import datetime
from typing import Literal
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation

from desk.config import Network
from desk.exec.orders import transition
from desk.exec.venue import SignedTx

JournalStatus = Literal["signed", "sent", "confirmed", "failed", "expired", "unknown"]
UNRESOLVED = ["signed", "unknown"]


class Killed(Exception):
    pass


class NonceInFlight(Exception):
    pass


async def killed(conn: AsyncConnection, network: Network) -> bool:
    row = await (
        await conn.execute("select killed from desk.desk_state where network = %s", (network,))
    ).fetchone()
    return bool(row["killed"])


async def halted(conn: AsyncConnection, network: Network) -> bool:
    row = await (
        await conn.execute(
            "select killed or locked as halted from desk.desk_state where network = %s", (network,)
        )
    ).fetchone()
    return bool(row["halted"])


async def record_signed(
    conn: AsyncConnection,
    network: Network,
    tx: SignedTx,
    order_id: UUID,
    md_ts: datetime | None,
    *,
    protective: bool,
) -> None:
    try:
        async with conn.transaction():
            state = await (
                await conn.execute(
                    "select killed from desk.desk_state where network = %s for share", (network,)
                )
            ).fetchone()
            if state["killed"] and not protective:
                raise Killed(f"{network} kill switch is engaged")
            await conn.execute(
                "insert into desk.tx_journal (network, api_key_index, nonce, order_id, tx_type, tx_info, "
                "tx_hash, signed_at, expires_at) values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    network,
                    tx.api_key_index,
                    tx.nonce,
                    order_id,
                    tx.tx_type,
                    tx.tx_info,
                    tx.tx_hash,
                    tx.signed_at,
                    tx.expires_at,
                ),
            )
            await transition(
                conn,
                order_id,
                "submitted",
                "executor",
                {"tx_hash": tx.tx_hash, "nonce": tx.nonce, "api_key_index": tx.api_key_index},
                {"md_ts": md_ts},
            )
    except UniqueViolation as err:
        raise NonceInFlight(f"nonce {tx.nonce} on key {tx.api_key_index} has an unresolved tx") from err


async def mark(
    conn: AsyncConnection,
    network: Network,
    tx_hash: str,
    status: JournalStatus,
    *,
    error: str | None = None,
    sent_at: datetime | None = None,
) -> None:
    async with conn.transaction():
        await conn.execute(
            "update desk.tx_journal set status = %s, last_error = coalesce(%s, last_error), "
            "sent_at = coalesce(%s, sent_at) where network = %s and tx_hash = %s",
            (status, error, sent_at, network, tx_hash),
        )


async def expire(
    conn: AsyncConnection, network: Network, tx_hash: str, order_id: UUID, source: str, record: dict
) -> None:
    async with conn.transaction():
        await mark(conn, network, tx_hash, "expired", error=record["kind"])
        await transition(conn, order_id, "expired", source, record)


async def stuck(conn: AsyncConnection, network: Network, api_key_index: int) -> list[dict]:
    return await (
        await conn.execute(
            "select j.*, o.client_order_index, o.md_ts from desk.tx_journal j "
            "join desk.orders o on o.id = j.order_id where j.network = %s and j.api_key_index = %s "
            "and j.status = any(%s) and o.state = 'submitted' order by j.id",
            (network, api_key_index, UNRESOLVED),
        )
    ).fetchall()


async def unresolved(conn: AsyncConnection, network: Network) -> list[dict]:
    return await (
        await conn.execute(
            "select * from desk.tx_journal where network = %s and status = any(%s) order by id",
            (network, UNRESOLVED),
        )
    ).fetchall()


async def latest_for_order(conn: AsyncConnection, order_id: UUID) -> dict | None:
    return await (
        await conn.execute(
            "select * from desk.tx_journal where order_id = %s order by id desc limit 1", (order_id,)
        )
    ).fetchone()
