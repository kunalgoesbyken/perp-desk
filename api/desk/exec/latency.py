from psycopg import AsyncConnection

from desk.config import Network

STATS = ("md_to_ack_ms", "md_age_ms", "send_to_ack_ms")
QUANTILES = ("p50", "p95")


async def latency_report(conn: AsyncConnection, network: Network) -> dict:
    row = await (
        await conn.execute(
            "with t as (select o.latency_ms::float8 as md_to_ack_ms, "
            "extract(epoch from j.sent_at - o.md_ts)::float8 * 1000 as md_age_ms, "
            "extract(epoch from o.ack_ts - j.sent_at)::float8 * 1000 as send_to_ack_ms "
            "from desk.orders o join desk.tx_journal j on j.order_id = o.id and j.sent_at is not null "
            "where o.network = %s and o.md_ts is not null and o.ack_ts is not null) "
            "select count(*) as orders, "
            "percentile_cont(0.5) within group (order by md_to_ack_ms) as md_to_ack_ms_p50, "
            "percentile_cont(0.95) within group (order by md_to_ack_ms) as md_to_ack_ms_p95, "
            "percentile_cont(0.5) within group (order by md_age_ms) as md_age_ms_p50, "
            "percentile_cont(0.95) within group (order by md_age_ms) as md_age_ms_p95, "
            "percentile_cont(0.5) within group (order by send_to_ack_ms) as send_to_ack_ms_p50, "
            "percentile_cont(0.95) within group (order by send_to_ack_ms) as send_to_ack_ms_p95 "
            "from t",
            (network,),
        )
    ).fetchone()
    return {
        "network": network,
        "orders": row["orders"],
        **{s: {q: row[f"{s}_{q}"] for q in QUANTILES} for s in STATS},
    }
