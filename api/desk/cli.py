import asyncio
import sys

import typer

from desk import obs
from desk import settings as desk_settings
from desk.migrate import migrate

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

app = typer.Typer(no_args_is_help=True)


@app.callback()
def main() -> None:
    s = desk_settings.get()
    obs.configure(json=s.log_json, level=s.log_level, secrets=s.secret_values(), network=s.network)


@app.command("migrate")
def migrate_cmd() -> None:
    applied = asyncio.run(migrate(desk_settings.get().database_url))
    typer.echo(f"applied {len(applied)} migration(s)")
