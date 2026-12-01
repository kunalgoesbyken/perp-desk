from desk.exec.reconcile import ReconcileReport, reconcile
from desk.exec.submit import Executor
from desk.risk.mainnet_lock import relock

ACTOR = "boot"


async def boot(ex: Executor) -> ReconcileReport:
    await relock(ex.conn, ex.network, ACTOR)
    return await reconcile(ex, "startup", ACTOR)
