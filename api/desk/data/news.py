import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import httpx
import structlog
from psycopg import AsyncConnection

from desk import config
from desk.data.quality import FeedStatus

log = structlog.get_logger()

FEAR_GREED = "fear_greed"
TRACKING_PREFIX = "utm_"
NEWS_CHANNEL = "news"
USER_AGENT = "perp-desk/0.1"


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def plain_text(markup: str) -> str:
    parser = _Text()
    parser.feed(markup)
    parser.close()
    return " ".join("".join(parser.parts).split())


def clean_url(url: str) -> str:
    parts = urlsplit(url)
    query = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.startswith(TRACKING_PREFIX)
    ]
    return urlunsplit(parts._replace(query=urlencode(query)))


def content_hash(title: str, summary: str) -> str:
    return hashlib.sha256(f"{title}\n{summary}".encode()).hexdigest()


def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=config.desk()["http"]["timeout_s"],
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    )


def _entries(content: bytes, source: str) -> list[tuple]:
    rows = []
    for entry in feedparser.parse(content).entries:
        link, title = entry.get("link"), plain_text(entry.get("title", ""))
        if not link or not title:
            continue
        summary = plain_text(entry.get("summary", ""))
        published = entry.get("published_parsed")
        rows.append(
            (
                source,
                clean_url(link),
                title,
                summary,
                datetime(*published[:6], tzinfo=UTC) if published else None,
                content_hash(title, summary),
            )
        )
    return rows


async def _upsert_news(conn: AsyncConnection, rows: list[tuple], fetched_at: datetime) -> int:
    changed = 0
    async with conn.cursor() as cur:
        for row in rows:
            await cur.execute(
                "insert into market.news "
                "(source, url, title, summary, published_at, content_hash, fetched_at) "
                "values (%s, %s, %s, %s, %s, %s, %s) on conflict (url) do update set "
                "source = excluded.source, title = excluded.title, summary = excluded.summary, "
                "published_at = excluded.published_at, content_hash = excluded.content_hash, "
                "fetched_at = excluded.fetched_at "
                "where market.news.content_hash is distinct from excluded.content_hash",
                (*row, fetched_at),
            )
            changed += cur.rowcount
    await conn.commit()
    return changed


async def poll_feeds(
    conn: AsyncConnection,
    client: httpx.AsyncClient,
    feeds: dict[str, str],
    now: datetime | None = None,
) -> dict[str, int]:
    now = now or datetime.now(UTC)
    changed: dict[str, int] = {}
    for source, url in feeds.items():
        response = await client.get(url)
        response.raise_for_status()
        changed[source] = await _upsert_news(conn, _entries(response.content, source), now)
    return changed


async def sync_fear_greed(conn: AsyncConnection, client: httpx.AsyncClient, url: str) -> int:
    response = await client.get(url)
    response.raise_for_status()
    changed = 0
    async with conn.cursor() as cur:
        for point in response.json()["data"]:
            await cur.execute(
                "insert into market.sentiment (source, ts, value, label) values (%s, %s, %s, %s) "
                "on conflict (source, ts) do update set value = excluded.value, label = excluded.label "
                "where (market.sentiment.value, market.sentiment.label) "
                "is distinct from (excluded.value, excluded.label)",
                (
                    FEAR_GREED,
                    datetime.fromtimestamp(int(point["timestamp"]), UTC),
                    point["value"],
                    point["value_classification"],
                ),
            )
            changed += cur.rowcount
    await conn.commit()
    return changed


async def _sentiment_is_fresh(conn: AsyncConnection, now: datetime) -> bool:
    row = await (
        await conn.execute("select max(ts) as t from market.sentiment where source = %s", (FEAR_GREED,))
    ).fetchone()
    return row["t"] is not None and now - row["t"] < timedelta(days=1)


async def run_news_poller(pool, client: httpx.AsyncClient, status: FeedStatus) -> None:
    cfg = config.desk()["news"]
    while True:
        try:
            async with pool.connection() as conn:
                changed = await poll_feeds(conn, client, cfg["feeds"])
                if not await _sentiment_is_fresh(conn, datetime.now(UTC)):
                    changed[FEAR_GREED] = await sync_fear_greed(conn, client, cfg["fear_greed_url"])
            log.info("news.polled", **changed)
            for source in cfg["feeds"]:
                await status.seen(NEWS_CHANNEL, source)
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("news.poll_failed", error=type(exc).__name__)
            await status.error(NEWS_CHANNEL, "", f"{type(exc).__name__}: {exc}")
        await asyncio.sleep(cfg["poll_every_s"])
