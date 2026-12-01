import pytest
from lighter_fake import FakeLighter, hours, utc

from desk.data.backfill import LOCK_NAME, BackfillBusy, backfill
from desk.db import advisory_lock, advisory_unlock, connect

UNTIL = utc(2026, 11, 20, 12)


async def test_backfill_is_refused_while_another_session_holds_the_lock(own_dsn: str) -> None:
    fake = FakeLighter(now=UNTIL + hours(1))
    async with connect(own_dsn) as holder, connect(own_dsn) as other:
        assert await advisory_lock(holder, LOCK_NAME)
        with pytest.raises(BackfillBusy):
            await backfill(other, fake.rest(), ["BTC"], ["1h"], 1, UNTIL)
        assert fake.calls == []
        await advisory_unlock(holder, LOCK_NAME)
        result = await backfill(other, fake.rest(), ["BTC"], ["1h"], 1, UNTIL)
        assert result.inserted["candles_1h:BTC"] == 24
