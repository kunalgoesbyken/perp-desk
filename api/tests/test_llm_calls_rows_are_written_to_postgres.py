import pytest
import respx
from llm_support import (
    BAD_VERDICT,
    GEMINI_URL,
    GOOD_VERDICT,
    MESSAGES,
    SAFE_DEFAULT,
    chain_of,
    make_ctx,
    models_file,
    reply,
)

from desk.agents.llm import db_recorder, structured
from desk.agents.schemas import ResearchVerdict
from desk.db import connect


async def test_llm_calls_rows_are_written_to_postgres(llm_env: None, db_dsn: str) -> None:
    async with connect(db_dsn) as conn:
        run = await (
            await conn.execute(
                """
                insert into desk.runs (network, kind, symbol, as_of, model_profile, created_by)
                values ('paper', 'live', 'BTC', now(), 'free', 'test') returning id
                """
            )
        ).fetchone()
        await conn.commit()

    ctx, _ = make_ctx(
        models=models_file(chain_of("free", "gemini-3.5-flash-lite")),
        run_id=run["id"],
        recorder=db_recorder(lambda: connect(db_dsn)),
    )
    with respx.mock() as router:
        router.post(GEMINI_URL).mock(side_effect=[reply(BAD_VERDICT, 90, 10), reply(GOOD_VERDICT, 110, 30)])
        await structured("research_mgr", ResearchVerdict, MESSAGES, ctx=ctx, default=SAFE_DEFAULT)

    async with connect(db_dsn) as conn:
        rows = await (
            await conn.execute(
                "select * from desk.llm_calls where run_id = %s order by attempt", (run["id"],)
            )
        ).fetchall()
        await conn.execute("delete from desk.runs where id = %s", (run["id"],))
        await conn.commit()

    assert [(r["attempt"], r["ok"], r["tokens_in"], r["tokens_out"]) for r in rows] == [
        (1, False, 90, 10),
        (2, True, 110, 30),
    ]
    first = rows[0]
    assert first["node"] == "research_mgr"
    assert first["provider"] == "gemini"
    assert first["model"] == "gemini-3.5-flash-lite"
    assert first["output_mode"] == "json_schema"
    assert first["request"]["messages"] == MESSAGES
    assert first["request"]["params"]["max_completion_tokens"] == 1500
    assert "conviction below 0.35" in first["error"]
    assert "stance" in first["response"]
    assert float(first["cost_usd"]) == 0
    assert first["latency_ms"] >= 0
    assert rows[1]["error"] is None
    assert rows[1]["request"]["messages"][-1]["role"] == "user"
    assert pytest.approx(0) == float(rows[1]["cost_usd"])
