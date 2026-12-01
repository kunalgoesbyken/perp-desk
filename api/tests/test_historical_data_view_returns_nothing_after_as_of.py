import psycopg
from data_seed import AS_OF, BASE, make_run, seed_market, seed_news_and_sentiment

from desk.data.asof import DataView


async def test_every_read_is_at_or_before_as_of_and_later_rows_stay_hidden(
    db: psycopg.AsyncConnection,
) -> None:
    await seed_market(db)
    await seed_news_and_sentiment(db)
    run_id = await make_run(db)
    view = DataView(db, AS_OF, run_id)

    candles = await view.candles("BTC", "15m", 500)
    funding = await view.funding("BTC", BASE)
    oi = await view.oi_hourly("BTC", BASE)
    ctx = await view.market_ctx_latest("BTC")
    book = await view.book_top_latest("BTC")
    news = await view.news(50, BASE)
    sentiment = await view.sentiment_latest()

    assert len(candles) == 48 and max(c.close_time for c in candles) == AS_OF
    assert max(f.time for f in funding) == AS_OF
    assert max(o.hour for o in oi) == AS_OF
    assert ctx.ts <= AS_OF and book.ts <= AS_OF
    assert [n.title for n in news] == ["early"]
    assert [(s.source, s.value) for s in sentiment] == [("fear_greed", 25)]

    later = await (
        await db.execute(
            "select (select count(*) from market.candles where close_time > %(t)s) as candles, "
            "(select count(*) from market.funding where time > %(t)s) as funding, "
            "(select count(*) from market.oi_hourly where hour > %(t)s) as oi, "
            "(select count(*) from market.market_ctx where ts > %(t)s) as ctx, "
            "(select count(*) from market.book_top where ts > %(t)s) as book, "
            "(select count(*) from market.news where greatest(published_at, fetched_at) > %(t)s) as news",
            {"t": AS_OF},
        )
    ).fetchone()
    assert all(n > 0 for n in later.values())

    reads = await (
        await db.execute(
            "select max(data_ts) as latest, count(*) as n, count(distinct table_name) as tables "
            "from desk.run_reads where run_id = %s",
            (run_id,),
        )
    ).fetchone()
    assert reads["latest"] <= AS_OF
    assert reads["tables"] == 7
    expected = len(candles) + len(funding) + len(oi) + 2 + len(news) + len(sentiment)
    assert reads["n"] == expected


async def test_refs_follow_the_documented_formats(db: psycopg.AsyncConnection) -> None:
    await seed_market(db)
    await seed_news_and_sentiment(db)
    view = DataView(db, AS_OF)
    candle = (await view.candles("BTC", "15m", 1))[0]
    assert candle.ref == "candles:BTC:15m:2026-11-20T11:45:00+00:00"
    assert (await view.book_top_latest("BTC")).ref == "book_top:BTC:2026-11-20T12:00:00+00:00"
    assert (await view.funding("BTC", AS_OF))[0].ref == "funding:BTC:2026-11-20T12:00:00+00:00"
    assert (await view.oi_hourly("BTC", AS_OF))[0].ref == "oi_hourly:BTC:2026-11-20T12:00:00+00:00"
    assert (await view.market_ctx_latest("BTC")).ref == "market_ctx:BTC:2026-11-20T12:00:00+00:00"
    assert (await view.sentiment_latest())[0].ref == "sentiment:fear_greed:2026-11-20T00:00:00+00:00"
    assert (await view.news(1))[0].ref.startswith("news:")
