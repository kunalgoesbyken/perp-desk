from pathlib import Path

import structlog

from desk.db import connect

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"
log = structlog.get_logger()


def _files(migrations_dir: Path) -> list[tuple[str, str]]:
    return [(p.name, p.read_text(encoding="utf-8")) for p in sorted(migrations_dir.glob("*.sql"))]


async def migrate(dsn: str, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    files = _files(migrations_dir)
    applied_now: list[str] = []
    async with connect(dsn) as conn:
        await conn.execute("select pg_advisory_lock(hashtext('desk.migrate'))")
        try:
            await conn.execute(
                "create table if not exists public.schema_migrations "
                "(name text primary key, applied_at timestamptz not null default now())"
            )
            await conn.commit()
            done = {
                r["name"]
                for r in await (await conn.execute("select name from public.schema_migrations")).fetchall()
            }
            for name, sql in files:
                if name in done:
                    continue
                async with conn.transaction():
                    await conn.execute(sql)
                    await conn.execute("insert into public.schema_migrations (name) values (%s)", (name,))
                applied_now.append(name)
                log.info("migration.applied", name=name)
        finally:
            await conn.execute("select pg_advisory_unlock(hashtext('desk.migrate'))")
            await conn.commit()
    return applied_now
