import asyncio

import psycopg
import pytest

from desk.migrate import migrate


async def test_second_migrate_run_applies_nothing(fresh_db_dsn: object) -> None:
    dsn = fresh_db_dsn()
    first = await migrate(dsn)
    second = await migrate(dsn)
    assert first and second == []


async def test_concurrent_migrate_runs_apply_each_file_once(fresh_db_dsn: object) -> None:
    dsn = fresh_db_dsn()
    a, b = await asyncio.gather(migrate(dsn), migrate(dsn))
    assert sorted(a + b) == sorted(set(a + b))
    assert len(a + b) >= 1


@pytest.mark.parametrize("network", ["devnet", "PAPER", ""])
async def test_unknown_network_is_rejected(db: psycopg.AsyncConnection, network: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        await db.execute(
            "insert into desk.alerts_outbox (network, kind, severity, message) values (%s, 'x', 'info', 'x')",
            (network,),
        )


@pytest.mark.parametrize(
    "statement", ["update desk.gate_audit set passed = true", "delete from desk.gate_audit"]
)
async def test_gate_audit_is_append_only(db: psycopg.AsyncConnection, statement: str) -> None:
    await db.execute(
        "insert into desk.gate_audit (network, subject_type, subject_id, order_class, passed, checks, actor) "
        "values ('paper', 'order', 'x', 'opening', false, '[]', 'test')"
    )
    with pytest.raises(psycopg.errors.RaiseException):
        await db.execute(statement)


async def test_client_order_index_starts_above_epoch_millis(db: psycopg.AsyncConnection) -> None:
    row = await (
        await db.execute(
            "select nextval('desk.client_order_index_seq') as coi, "
            "(extract(epoch from now()) * 1000)::bigint - 600000 as floor"
        )
    ).fetchone()
    assert row["coi"] >= row["floor"]
    assert row["coi"] < 2**48


async def test_mainnet_starts_locked(db: psycopg.AsyncConnection) -> None:
    rows = await (await db.execute("select network, locked from desk.desk_state order by network")).fetchall()
    assert {r["network"]: r["locked"] for r in rows} == {"mainnet": True, "paper": False, "testnet": False}


async def test_data_gaps_view_reports_a_missing_hour(db: psycopg.AsyncConnection) -> None:
    await db.execute(
        "insert into market.funding (source_network, symbol, time, rate_per_hour) values "
        "('mainnet', 'BTC', '2026-01-01T00:00Z', 0), ('mainnet', 'BTC', '2026-01-01T01:00Z', 0), "
        "('mainnet', 'BTC', '2026-01-01T03:00Z', 0)"
    )
    rows = await (
        await db.execute(
            "select gap_start, gap_end from market.data_gaps where dataset = 'funding' and symbol = 'BTC'"
        )
    ).fetchall()
    assert [(r["gap_start"].hour, r["gap_end"].hour) for r in rows] == [(2, 3)]
