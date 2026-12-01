import hmac

from psycopg import AsyncConnection

from desk import config
from desk.alerts import alert
from desk.config import Network

MAINNET: Network = "mainnet"


class WrongPhrase(ValueError):
    pass


async def _set_locked(conn: AsyncConnection, locked: bool, actor: str) -> bool:
    async with conn.transaction():
        row = await (
            await conn.execute(
                "update desk.desk_state set locked = %s, mode = 'approval', version = version + 1, "
                "updated_at = now(), updated_by = %s where network = %s and locked <> %s returning version",
                (locked, actor, MAINNET, locked),
            )
        ).fetchone()
    return row is not None


async def unlock(conn: AsyncConnection, phrase: str, actor: str) -> bool:
    if not hmac.compare_digest(phrase.strip().encode(), config.mainnet_lock().phrase.encode()):
        raise WrongPhrase("the unlock phrase does not match")
    changed = await _set_locked(conn, False, actor)
    if changed:
        await alert(
            conn, MAINNET, "mainnet_lock", "critical", f"mainnet unlocked by {actor}, approval mode forced"
        )
    return changed


async def relock(conn: AsyncConnection, network: Network, actor: str) -> bool:
    if network != MAINNET:
        return False
    changed = await _set_locked(conn, True, actor)
    if changed:
        await alert(conn, MAINNET, "mainnet_lock", "warn", f"mainnet re-locked by {actor}")
    return changed
