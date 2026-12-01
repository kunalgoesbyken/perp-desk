from typing import Literal

import structlog
from psycopg import AsyncConnection

from desk import config
from desk.config import Network

Severity = Literal["info", "warn", "critical"]
log = structlog.get_logger()


async def alert(conn: AsyncConnection, network: Network, kind: str, severity: Severity, message: str) -> None:
    text = f"{config.alerts().prefixes[network]} {message}"
    async with conn.transaction():
        await conn.execute(
            "insert into desk.alerts_outbox (network, kind, severity, message) values (%s, %s, %s, %s)",
            (network, kind, severity, text),
        )
    log.info("alert.queued", kind=kind, severity=severity, message=text)
